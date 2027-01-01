"""Focused whiteboard regressions; run by make check (Python + Node)."""

import argparse
import contextlib
import html.parser
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
MODULE = importlib.util.spec_from_file_location("wb", HERE / "wb.py")
wb = importlib.util.module_from_spec(MODULE)
MODULE.loader.exec_module(wb)


class CopyButtonParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.command = None

    def handle_starttag(self, tag, attrs):
        if tag == "button":
            self.command = dict(attrs).get("data-copy", self.command)


class EditorCommandTests(unittest.TestCase):
    def test_copied_command_preserves_literal_paths(self):
        template = (HERE / "template.html").read_text()
        helpers = "\n".join(line for line in template.splitlines()
                            if line.startswith(("const shellQuote =", "const editorCommand =")))
        card = re.search(r"function hunkCard\(id, note\) \{.*?^\}", template, re.M | re.S).group()
        # Exercise the real card, including HTML escaping and attribute decoding.
        script = """
const input = JSON.parse(process.argv[1]);
const M = {repo: input.repo};
const H = {test: {file: input.file, symbols: [], added: 1, removed: 0, new_start: 7, index: 1}};
const hunkChapter = {}, hid = s => s, SAMPLED = new Set();
let hunkInstance = 0;
const esc = s => String(s).replace(/[&<>"']/g,
    c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
""" + helpers + "\n" + card + '\nconsole.log(hunkCard("test"));'
        filenames = [
            "normal.txt", "space in name.txt", "quote's.txt", '-leading.txt',
            "$(touch WB_COPY_EXECUTED).txt", "`touch WB_COPY_EXECUTED`.txt",
            "semi;touch WB_COPY_EXECUTED;.txt", "line\nbreak.txt", 'double"&<name>.txt',
            "back\\slash.txt", "日本語.txt",
        ]
        with tempfile.TemporaryDirectory() as tmp:
            repo = str(Path(tmp) / "repo's directory")
            for filename in filenames:
                with self.subTest(filename=filename):
                    page = subprocess.run(
                        ["node", "-e", script, json.dumps({"repo": repo, "file": filename})],
                        check=True, capture_output=True, text=True,
                    ).stdout
                    parser = CopyButtonParser()
                    parser.feed(page)
                    self.assertIsNotNone(parser.command)
                    # Replace the editor with an argv recorder in a disposable directory.
                    result = subprocess.run(
                        ["bash", "-c", 'nvim() { printf "%s\\0" "$@"; }\n' + parser.command],
                        cwd=tmp, check=True, capture_output=True,
                    )
                    expected = ["+7", "--", f"{repo}/{filename}"]
                    self.assertEqual(result.stdout.decode().split("\0")[:-1], expected)
                    self.assertFalse((Path(tmp) / "WB_COPY_EXECUTED").exists())


def spec_fixture():
    """Smallest valid spec: a top pin on the architecture picture (the 30-second
    view) and one chapter, with a lesser pin, covering the fixture hunk."""
    return {
        "title": "Guard the old entry point",
        "risk": "low",
        "tagline": "The old entry point now passes through the new guard.",
        "verdict": {
            "call": "ready to merge",
            "because": "The inspected path and focused checks support this change.",
            "evidence": [{"command": "make test", "status": "passed", "result": "Focused checks passed."}],
            "unverified": "External integration behavior was not exercised.",
        },
        "architecture": {"after": {"mermaid": 'flowchart LR\n  A["Old entry point"] --> G["New guard"]:::added',
                                   "links": {"New guard": "file#1"},
                                   "pins": [{"node": "New guard", "kind": "risk", "level": "medium", "top": True,
                                             "label": "Unsigned callers break",
                                             "text": "Scripts that never signed requests now get refused.",
                                             "do": "Sign scripts before deploying"}]}},
        "chapters": [{
            "id": "guard", "title": "Every request meets the guard", "risk": "low",
            "caption": "Requests from the old entry point now meet the guard first.",
            "diagram": {
                "mermaid": 'flowchart LR\n  R["Request"] --> G["Check the guard"]',
                "links": {"Check the guard": "file#1"},
                "notes": {"Check the guard": "Refuses unsigned requests."},
                "pins": [{"node": "Check the guard", "kind": "risk", "level": "low",
                          "label": "Refused callers retry at once", "text": "Watch the error rate after deploy."}],
            },
            "hunks": ["file#1"],
        }],
    }


def fixture_data(tmp, hunks=None, files=None):
    return {"meta": {"repo": tmp, "repo_name": "fixture", "base": "main", "head": "HEAD"},
            "files": files or [], "hunks": hunks or [{"id": "file#1", "file": "file", "noise": False}]}


def render_spec(spec, data=None):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        (out / "hunks.json").write_text(json.dumps(data or fixture_data(tmp)))
        (out / "spec.json").write_text(json.dumps(spec))
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            wb.cmd_render(argparse.Namespace(out=tmp, check=False, shot=False, no_open=True, browser=None))
        page = (out / "index.html").read_text()
        return json.loads(page.split("const D = ", 1)[1].split(";\nconst S =", 1)[0]), page, stdout.getvalue()


def rejects(test, spec, data=None):
    with test.assertRaises(SystemExit) as result:
        render_spec(spec, data)
    test.assertEqual(result.exception.code, 1)


def sliced_data(tmp):
    """One file, two hunks: new lines 10-15 (one line replaced, one added) and 40-42."""
    first = {"id": "app.py#1", "file": "app.py", "index": 1, "old_path": "app.py", "new_path": "app.py",
             "old_start": 10, "new_start": 10, "added": 2, "removed": 1, "symbols": [], "noise": False,
             "patch": " a\n b\n-old c\n+new c\n+added d\n e\n f"}
    second = {**first, "id": "app.py#2", "index": 2, "old_start": 39, "new_start": 40, "added": 1, "removed": 0,
              "patch": " x\n+y\n z"}
    return fixture_data(tmp, hunks=[first, second], files=[{"path": "app.py", "old_path": "app.py", "status": "modified",
                                                         "binary": False, "added": 3, "removed": 1,
                                                         "hunks": ["app.py#1", "app.py#2"]}])


def spotted_spec():
    """The fixture with chapter code: the pinned node and one plain node have lines."""
    spec = spec_fixture()
    spec["architecture"]["after"]["links"] = {"New guard": "app.py#2"}
    spec["architecture"]["after"]["code"] = {"New guard": []}
    spec["chapters"][0]["hunks"] = ["app.py"]
    diagram = spec["chapters"][0]["diagram"]
    diagram["mermaid"] = 'flowchart TD\n  R["Request"] --> G["Check the guard"]'
    diagram["links"] = {}
    diagram["code"] = {"Request": "app.py:L41", "Check the guard": ["app.py:L12-13"]}
    return spec


class KeySpotTests(unittest.TestCase):
    """Each meaningful node names its few changed lines; render slices them
    from the diff and the page opens them in a drawer from the diagram."""

    def setUp(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = sliced_data(tmp)
        self.by_id = {h["id"]: h for h in data["hunks"]}
        self.by_file = {"app.py": ["app.py#1", "app.py#2"]}

    def test_a_range_keeps_its_lines_and_the_removals_between_them(self):
        [x] = wb.slice_lines("app.py:L12-13", self.by_id, self.by_file)
        self.assertEqual(x["patch"], "-old c\n+new c\n+added d")
        self.assertEqual(x["header"], "@@ -12,1 +12,2 @@")
        self.assertEqual((x["of"], x["lines"], x["added"], x["removed"]), ("app.py#1", "L12-13", 2, 1))

    def test_a_range_across_hunks_gives_one_excerpt_each(self):
        got = wb.slice_lines("app.py:L10-45", self.by_id, self.by_file)
        self.assertEqual([x["of"] for x in got], ["app.py#1", "app.py#2"])
        self.assertEqual(got[1]["patch"], " x\n+y\n z")
        self.assertEqual(got[1]["lines"], "L40-42")

    def test_shared_indentation_is_hidden(self):
        h = {**self.by_id["app.py#1"], "patch": "         if ok:\n-            old()\n+            new()\n\\ No newline at end of file"}
        [x] = wb.slice_lines("app.py:L10-11", {"app.py#1": h}, {"app.py": ["app.py#1"]})
        self.assertEqual(x["patch"], " if ok:\n-    old()\n+    new()\n\\ No newline at end of file")
        self.assertEqual(x["dedent"], 8)

    def test_ranges_without_a_changed_line_are_refused(self):
        for ref in ("app.py:L10-11", "app.py:L100", "other.py:L12", "app.py:L13-12", "app.py:L0", "app.py#1"):
            with self.subTest(ref=ref):
                self.assertIsNone(wb.slice_lines(ref, self.by_id, self.by_file))

    def test_code_maps_are_validated(self):
        for code in ({"Check the guard": "app.py#1"}, {"Check the guard": 12}, {"Check the guard": ["app.py"]},
                     ["app.py:L12"]):
            with self.subTest(code=code):
                spec = spotted_spec()
                spec["chapters"][0]["diagram"]["code"] = code
                self.assertTrue(any("code must map" in e for e in wb.spec_errors(spec)))
        self.assertEqual(wb.spec_errors(spotted_spec()), [])

    def test_a_bad_line_ref_is_rejected(self):
        for ref in ("app.py:L1-2", "app.py:L14-15", "missing.py:L3"):
            with self.subTest(ref=ref), tempfile.TemporaryDirectory() as tmp:
                spec = spotted_spec()
                spec["chapters"][0]["diagram"]["code"]["Check the guard"] = ref
                rejects(self, spec, sliced_data(tmp))

    def test_spots_put_the_most_severe_pin_first_and_default_links(self):
        with tempfile.TemporaryDirectory() as tmp:
            page, _, out = render_spec(spotted_spec(), sliced_data(tmp))
        diagram = page["spec"]["chapters"][0]["diagram"]
        # "Request" comes first in the spec, but the pinned node leads.
        self.assertEqual([(s["node"], s["pins"]) for s in diagram["spots"]],
                         [("Check the guard", [2]), ("Request", [])])
        self.assertEqual(diagram["spots"][0]["excerpts"], ["app.py#1:L12-13"])
        self.assertEqual(page["excerpts"]["app.py#2:L41-41"]["patch"], "+y")
        self.assertEqual(diagram["links"], {"Request": "app.py#2", "Check the guard": "app.py#1"})
        self.assertEqual(page["pins"][1]["hunks"], ["app.py#1"])  # pins follow the node's code
        self.assertEqual(page["spec"]["architecture"]["after"]["spots"], [])  # [] = no lines on purpose
        self.assertIn("in all spots/in chapter): guard 2 spots, opens 3, 4/4", out)
        self.assertNotIn("has no code", out)

    def test_report_names_uncoded_pins_and_oversized_spots(self):
        hunks = [{"id": "big.py#1", "file": "big.py", "index": 1, "old_path": "big.py", "new_path": "big.py",
                  "old_start": 0, "new_start": 1, "added": 50, "removed": 0, "symbols": [], "noise": False,
                  "patch": "\n".join(f"+line {i}" for i in range(50))}]
        spec = spec_fixture()
        spec["architecture"]["after"]["links"] = {}
        spec["chapters"][0]["diagram"]["links"] = {}
        spec["chapters"][0]["diagram"]["code"] = {"Request": "big.py:L1-50"}
        spec["chapters"][0]["hunks"] = ["big.py"]
        with tempfile.TemporaryDirectory() as tmp:
            _, _, out = render_spec(spec, fixture_data(tmp, hunks))
        self.assertIn("code: pin 1 'Unsigned callers break' has no code", out)
        self.assertIn("code: pin 2 'Refused callers retry at once' has no code", out)
        self.assertIn("node 'Request' shows 50 changed lines", out)


class PinLinesTests(unittest.TestCase):
    """A pin can name its own lines; they join its node's key spot, first and
    badged, or make one when the node names no code."""

    def render(self, spec):
        with tempfile.TemporaryDirectory() as tmp:
            page, _, out = render_spec(spec, sliced_data(tmp))
        return page, out

    def test_pin_lines_make_a_spot_on_a_node_without_code(self):
        spec = spotted_spec()
        diagram = spec["chapters"][0]["diagram"]
        diagram["code"] = {"Request": "app.py:L41"}
        diagram["pins"][0]["lines"] = "app.py:L12-13"  # a string works like a one-item list
        page, out = self.render(spec)
        d = page["spec"]["chapters"][0]["diagram"]
        self.assertEqual([(s["node"], s["pins"], s["excerpts"]) for s in d["spots"]],
                         [("Check the guard", [2], ["app.py#1:L12-13"]), ("Request", [], ["app.py#2:L41-41"])])
        self.assertEqual(d["spots"][0]["badges"], {"app.py#1:L12-13": 2})
        self.assertEqual(page["pins"][1]["hunks"], ["app.py#1"])  # pins follow their own lines
        self.assertEqual(d["links"]["Check the guard"], "app.py#1")
        self.assertNotIn("has no code", out)

    def test_pin_lines_come_before_the_node_code_without_repeats(self):
        spec = spotted_spec()
        diagram = spec["chapters"][0]["diagram"]
        diagram["code"]["Check the guard"] = ["app.py:L12-13", "app.py:L41"]
        diagram["pins"][0]["lines"] = ["app.py:L41"]
        page, _ = self.render(spec)
        [spot, _] = page["spec"]["chapters"][0]["diagram"]["spots"]
        self.assertEqual(spot["excerpts"], ["app.py#2:L41-41", "app.py#1:L12-13"])
        self.assertEqual(spot["badges"], {"app.py#2:L41-41": 2})

    def test_spots_rank_by_their_most_severe_pin(self):
        spec = spotted_spec()
        diagram = spec["chapters"][0]["diagram"]
        diagram["pins"].append({"node": "Request", "kind": "risk", "level": "medium", "label": "Retries pile up",
                                "text": "A busy client can queue many refused calls.", "lines": ["app.py:L41"]})
        spec["architecture"]["after"]["pins"][0]["level"] = "high"  # still the most severe, so still top
        page, _ = self.render(spec)
        spots = page["spec"]["chapters"][0]["diagram"]["spots"]
        self.assertEqual([(s["node"], s["pins"]) for s in spots], [("Request", [3]), ("Check the guard", [2])])

    def test_area_pins_need_no_lines(self):
        spec = spotted_spec()
        diagram = spec["chapters"][0]["diagram"]
        diagram["code"] = {"Request": "app.py:L41"}
        _, out = self.render(spec)
        self.assertIn("code: pin 2 'Refused callers retry at once' has no code", out)
        diagram["pins"][0]["lines"] = []
        page, out = self.render(spec)
        self.assertNotIn("has no code", out)
        self.assertEqual([s["node"] for s in page["spec"]["chapters"][0]["diagram"]["spots"]], ["Request"])

    def test_pin_lines_are_validated(self):
        for lines in ("app.py#1", ["app.py"], [12], {"a": 1}):
            with self.subTest(lines=lines):
                spec = spotted_spec()
                spec["chapters"][0]["diagram"]["pins"][0]["lines"] = lines
                self.assertTrue(any("lines must be line refs" in e for e in wb.spec_errors(spec)))
        for ref in ("app.py:L1-2", "missing.py:L3"):
            with self.subTest(ref=ref), tempfile.TemporaryDirectory() as tmp:
                spec = spotted_spec()
                spec["chapters"][0]["diagram"]["pins"][0]["lines"] = [ref]
                rejects(self, spec, sliced_data(tmp))


class EmbeddedDataTests(unittest.TestCase):
    def test_script_tokens_are_escaped_and_round_trip(self):
        attack = '<!-- <script> </script><script>alert("bad")</script> & 日本語'
        spec = spec_fixture()
        spec["tagline"] = attack
        with tempfile.TemporaryDirectory() as tmp:
            data = fixture_data(tmp, [{"id": "file#1", "file": "file", "noise": False, "patch": attack}])
            restored, page, _ = render_spec(spec, data)
        blob = page.split("const D = ", 1)[1].split(";\nconst S =", 1)[0]
        self.assertNotIn("<", blob)
        self.assertEqual(restored["hunks"]["file#1"]["patch"], attack)
        self.assertEqual(restored["spec"]["tagline"], attack)
        self.assertEqual(page.count("</script>"), 5)


class SchemaTests(unittest.TestCase):
    def test_fixture_is_valid_and_reports_words(self):
        self.assertEqual(wb.spec_errors(spec_fixture()), [])
        _, _, stdout = render_spec(spec_fixture())
        self.assertIn("words:", stdout)
        self.assertIn("2 diagrams, 2 pins (1 top)", stdout)
        self.assertRegex(stdout, r"words: 30s \d+ \(max 80\) · deep \+\d+ · \d+ behind node notes · \d+ in evidence rows")

    def test_retired_prose_fields_are_rejected(self):
        for key in wb.RETIRED:
            with self.subTest(key=key):
                spec = spec_fixture()
                spec[key] = "Six sentences of summary."
                self.assertTrue(any(repr(key) in e for e in wb.spec_errors(spec)))
        for key in wb.RETIRED_CHAPTER:
            with self.subTest(chapter_key=key):
                spec = spec_fixture()
                spec["chapters"][0][key] = "A long narrative."
                self.assertTrue(any(repr(key) in e for e in wb.spec_errors(spec)))

    def test_opening_picture_and_one_diagram_per_chapter_are_required(self):
        spec = spec_fixture()
        del spec["architecture"]
        self.assertTrue(any("architecture.after" in e for e in wb.spec_errors(spec)))
        spec = spec_fixture()
        del spec["chapters"][0]["diagram"]
        self.assertIn("chapter 1: every chapter needs exactly one diagram", wb.spec_errors(spec))
        spec = spec_fixture()
        spec["chapters"][0]["diagram"]["mermaid"] = " "
        self.assertTrue(wb.spec_errors(spec))

    def test_captions_are_two_sentences_at_most(self):
        spec = spec_fixture()
        spec["chapters"][0]["caption"] = "One. Two still fits, even with `make check.` inside."
        self.assertEqual(wb.spec_errors(spec), [])
        spec["chapters"][0]["caption"] = "One. Two. Three."
        self.assertTrue(any("3 sentences" in e for e in wb.spec_errors(spec)))
        rejects(self, spec)

    def test_word_budgets_are_errors(self):
        long = lambda n: " ".join(["word"] * n)
        cases = [
            (lambda s: s.__setitem__("tagline", long(26)), "tagline"),
            (lambda s: s["architecture"]["after"]["pins"][0].__setitem__("text", long(21)), "pin 1 text"),
            (lambda s: s["verdict"].__setitem__("because", long(41)), "verdict.because"),
            (lambda s: s["chapters"][0]["diagram"]["pins"][0].__setitem__("text", long(31)), "pin 1 text"),
            (lambda s: s["chapters"][0]["diagram"]["notes"].__setitem__("Check the guard", long(76)), "note"),
            (lambda s: s["chapters"][0].__setitem__("caption", long(46)), "caption"),
        ]
        for mutate, where in cases:
            with self.subTest(where=where):
                spec = spec_fixture()
                mutate(spec)
                errors = wb.spec_errors(spec)
                self.assertTrue(any(e.startswith("budget:") and where in e for e in errors), errors)
        # Exactly at budget is fine; link targets don't count as words.
        spec = spec_fixture()
        spec["tagline"] = long(24) + " [here](#hunk:file#1)"
        self.assertEqual(wb.spec_errors(spec), [])
        # A Deep pin keeps the roomier budget a top pin doesn't get.
        spec["chapters"][0]["diagram"]["pins"][0]["text"] = " ".join(f"w{i}" for i in range(30))
        self.assertEqual(wb.spec_errors(spec), [])

    def test_pins_need_kind_specific_fields(self):
        bad = [
            {"kind": "warning"},
            {"kind": "risk", "level": None},
            {"kind": "decision", "basis": "confirmed"},
            {"node": ""},
            {"text": ""},
            {"hunks": "file#1"},
        ]
        for change in bad:
            with self.subTest(change=change):
                spec = spec_fixture()
                spec["chapters"][0]["diagram"]["pins"][0].update(change)
                self.assertTrue(wb.spec_errors(spec))
        for basis in wb.BASES:
            spec = spec_fixture()
            spec["chapters"][0]["diagram"]["pins"][0].update(kind="decision", basis=basis)
            self.assertEqual(wb.spec_errors(spec), [])

    def test_evidence_entries_are_validated(self):
        for status in ("passed", "failed", "blocked", "skipped", "invented"):
            with self.subTest(status=status):
                spec = spec_fixture()
                spec["verdict"]["evidence"][0].update(status=status, label="unit tests")
                self.assertEqual(bool(wb.spec_errors(spec)), status == "invented")
        for key in ("because", "unverified"):
            spec = spec_fixture()
            spec["verdict"][key] = ""
            self.assertTrue(wb.spec_errors(spec))

    def test_plain_language_covers_pins_and_notes(self):
        jargon = "someInternalCall() anotherInternalCall() third_internal_call " * 4
        spec = spec_fixture()
        spec["chapters"][0]["diagram"]["notes"]["Check the guard"] = jargon
        spec["chapters"][0]["diagram"]["pins"][0]["text"] = jargon
        fields = [where for where, _, _ in wb.plain_language_report(spec)]
        self.assertIn("chapter 'guard' note 'Check the guard'", fields)
        self.assertIn("chapter 'guard' pin 1 text", fields)


class ZoomTests(unittest.TestCase):
    """30 s shows the verdict, one sentence, the architecture and its top pins;
    Deep adds the rest and never restates it."""

    def top_pin(self, **change):
        pin = {"node": "Old entry point", "kind": "risk", "level": "medium", "top": True, "do": "List callers that bypass it",
               "label": "Old callers stay unguarded", "text": "Anything that bypasses the old entry point skips the guard."}
        return {**pin, **change}

    def test_top_pins_are_one_or_two_on_the_architecture(self):
        spec = spec_fixture()
        spec["architecture"]["after"]["pins"].append(self.top_pin())
        self.assertEqual(wb.spec_errors(spec), [])
        spec["architecture"]["after"]["pins"].append(self.top_pin(label="A third top pin", text="Too many."))
        self.assertTrue(any("at most 2" in e for e in wb.spec_errors(spec)))
        spec = spec_fixture()
        spec["chapters"][0]["diagram"]["pins"][0].update(top=True, do="Watch the error rate")
        self.assertTrue(any("must sit on architecture.after" in e for e in wb.spec_errors(spec)))
        spec = spec_fixture()
        spec["architecture"]["after"]["pins"][0]["top"] = "yes"
        self.assertTrue(any('"top" must be true' in e for e in wb.spec_errors(spec)))
        spec = spec_fixture()
        del spec["architecture"]["after"]["pins"][0]["top"]
        self.assertTrue(any("mark the 1-2 pins" in e for e in wb.spec_errors(spec)))
        spec["architecture"]["after"]["pins"] = []
        spec["chapters"][0]["diagram"]["pins"] = []
        self.assertEqual(wb.spec_errors(spec), [])  # no pins, nothing to mark

    def test_nothing_hidden_in_deep_outranks_a_top_pin(self):
        for kind, level, outranks in (("blocker", None, True), ("risk", "high", True),
                                      ("risk", "medium", False), ("question", None, False)):
            with self.subTest(kind=kind, level=level):
                spec = spec_fixture()
                spec["chapters"][0]["diagram"]["pins"][0].update(kind=kind, level=level)
                errors = wb.spec_errors(spec)
                self.assertEqual(any("is more severe than top pin" in e for e in errors), outranks, errors)

    def test_the_30_second_view_has_a_hard_word_limit(self):
        spec = spec_fixture()
        spec["tagline"] = " ".join(f"t{i}" for i in range(25))
        spec["architecture"]["after"]["pins"][0].update(label=" ".join(f"a{i}" for i in range(8)),
                                                        text=" ".join(f"b{i}" for i in range(16)))
        self.assertEqual(wb.spec_errors(spec), [])  # 53 words: 25 + 8 + 16 + the 4-word action
        spec["architecture"]["after"]["pins"].append(self.top_pin(
            label=" ".join(f"c{i}" for i in range(8)), text=" ".join(f"d{i}" for i in range(15))))
        errors = wb.spec_errors(spec)
        self.assertIn("budget: the 30-second view has 81 words (max 80); shorten the tagline or the top pins", errors)
        rejects(self, spec)

    def test_restated_facts_are_rejected(self):
        spec = spec_fixture()
        spec["chapters"][0]["caption"] = "As said: the old entry point now passes through the new guard."
        errors = [e for e in wb.spec_errors(spec) if e.startswith("repeat:")]
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("chapter 'guard' caption restates tagline", errors[0])
        self.assertIn("Deep adds to the 30-second view", errors[0])
        rejects(self, spec)
        spec = spec_fixture()
        spec["verdict"]["unverified"] = "Scripts that never signed requests were not run."
        self.assertEqual(wb.spec_errors(spec), [])  # five shared words in a row is not a restatement
        spec["chapters"][0]["diagram"]["notes"]["Check the guard"] = "Scripts that never signed requests now fail."
        self.assertTrue(any("restates" in e for e in wb.spec_errors(spec)))

    def test_each_level_shows_its_own_words(self):
        counts = wb.word_count(spec_fixture())
        self.assertEqual(counts["30s"], 10 + 3 + 8 + 4)  # tagline and the top pin with its action
        self.assertEqual(counts["evidence"], 3)  # counted apart: honest evidence never costs prose
        spec = spec_fixture()
        spec["verdict"]["evidence"].append({"command": "make e2e", "status": "skipped", "label": "browser tests",
                                            "result": "No browser on this machine."})
        self.assertEqual(wb.word_count(spec)["30s"], counts["30s"] + 2)  # a check that did not pass is named up front
        self.assertEqual(wb.word_count(spec)["deep"], counts["deep"])
        self.assertEqual(counts["notes"], 3)
        self.assertGreater(counts["deep"], 0)

    def test_page_keys_and_shots_cover_both_levels(self):
        template = (HERE / "template.html").read_text()
        for snippet in ('if (k === "z")', 'else if (k === "1") setZoom("glance")', 'else if (k === "2") setZoom("deep")',
                        "<kbd>z</kbd> or <kbd>1</kbd> <kbd>2</kbd>", 'prefs.get("zoom") === "deep" ? "deep" : "glance"'):
            self.assertIn(snippet, template)
        self.assertNotIn("3 min", template)
        self.assertEqual([(name, zoom) for name, zoom, _ in wb.SHOTS],
                         [("screenshot.png", 1), ("screenshot-deep.png", 2), ("screenshot-drawer.png", 2)])
        self.assertEqual(wb.SCREEN, (1440, 900))
        self.assertEqual(dict((n, h) for n, _, h in wb.SHOTS)["screenshot.png"], 900)  # one screen


class VerdictTests(unittest.TestCase):
    def test_verdict_follows_blocker_pins_and_coverage(self):
        spec = spec_fixture()
        render_spec(spec)
        spec["architecture"]["after"]["pins"][0].update(kind="blocker")
        rejects(self, spec)  # ready to merge with a blocker
        spec["verdict"]["call"] = "changes needed"
        render_spec(spec)
        spec["architecture"]["after"]["pins"][0].update(kind="question")
        rejects(self, spec)  # changes needed without a blocker
        spec["verdict"]["call"] = "insufficient evidence"
        render_spec(spec)

    def test_ready_with_unexplained_changes_is_rejected(self):
        spec = spec_fixture()
        spec["chapters"][0]["hunks"] = []
        rejects(self, spec)
        spec["verdict"]["call"] = "insufficient evidence"
        restored, _, stdout = render_spec(spec)
        self.assertEqual(restored["unexplained"], ["file#1"])
        self.assertIn("1 unexplained", stdout)

    def test_bulk_groups_count_as_coverage(self):
        spec = spec_fixture()
        spec["chapters"][0]["hunks"] = []
        spec["bulk"] = [{"label": "Copied file", "text": "Identical to its source.", "hunks": ["file"], "basis": "mechanical", "compared": "Diffed against its source: identical."}]
        restored, _, stdout = render_spec(spec)
        self.assertEqual(restored["unexplained"], [])
        self.assertIn("coverage: 1 hunks, each counted once: 1 mechanical; 0 structurally unchanged, 0 unexplained", stdout)
        spec["bulk"][0]["role"] = "copied"
        self.assertTrue(wb.spec_errors(spec))
        spec["bulk"][0].pop("role")
        for basis in (None, "trusted"):  # how it was verified is required: a label is not evidence
            spec["bulk"][0]["basis"] = basis
            self.assertTrue(any("basis must be one of" in e for e in wb.spec_errors(spec)))

    def test_unknown_references_fail_everywhere(self):
        mutations = [
            lambda s: s["chapters"][0]["diagram"]["pins"][0].__setitem__("hunks", ["missing#1"]),
            lambda s: s["architecture"]["after"]["links"].__setitem__("New guard", "missing#1"),
            lambda s: s.__setitem__("bulk", [{"label": "x", "text": "y", "hunks": ["missing"], "basis": "reference"}]),
            lambda s: s["verdict"].__setitem__("unverified", "See [this](#hunk:missing#1)."),
            lambda s: s["chapters"][0]["diagram"]["notes"].__setitem__("Request", "See [this](#hunk:missing#2)."),
        ]
        for i, mutate in enumerate(mutations):
            with self.subTest(case=i):
                spec = spec_fixture()
                mutate(spec)
                rejects(self, spec)


class PinAndMapTests(unittest.TestCase):
    def test_top_pins_are_numbered_first_then_page_order(self):
        spec = spec_fixture()
        spec["architecture"]["after"]["pins"].insert(0, {
            "node": "New guard", "kind": "decision", "basis": "inferred",
            "label": "Guard, not rewrite", "text": "Keeps the old entry point."})
        restored, _, _ = render_spec(spec)
        pins = restored["pins"]
        self.assertEqual([(p["n"], p["label"], p["top"]) for p in pins],
                         [(1, "Unsigned callers break", True), (2, "Guard, not rewrite", False),
                          (3, "Refused callers retry at once", False)])
        self.assertEqual([p["where"] for p in pins], ["architecture.after", "architecture.after", "guard"])
        self.assertEqual(pins[0]["hunks"], ["file#1"])  # from the node's link
        self.assertEqual(restored["spec"]["chapters"][0]["diagram"]["pins"][0]["n"], 3)
        self.assertEqual(restored["tiers"]["30s"], wb.word_count(spec_fixture())["30s"])

    def test_file_roles(self):
        cases = {
            "src/app.py": "logic", "bin/link.sh": "logic", "src/package.py": "logic",
            "tests/test_link.py": "tests", "pkg/foo_test.go": "tests", "web/a.spec.ts": "tests",
            # test support is not shipped logic
            "app/fixtures/modal.html": "tests", "web/__mocks__/api.js": "tests", "e2e/login.ts": "tests",
            "pkg/testdata/in.json": "tests", "tests/conftest.py": "tests",
            "Makefile": "build", ".github/workflows/check.yml": "build", "bin/check.sh": "build",
            "web/package.json": "build", "Dockerfile": "build",
            "README.md": "docs", "docs/specs/plan.md": "docs", "docs/diagram.png": "docs",
            "skills/x/package-lock.json": "bulk", "go.sum": "bulk", "vendor/lib/a.go": "bulk",
            "static/app.min.js": "bulk",
        }
        for path, role in cases.items():
            with self.subTest(path=path):
                self.assertEqual(wb.file_role(path), role)

    def test_change_map_groups_files_with_role_and_risk(self):
        hunks = [{"id": "src/a.py#1", "file": "src/a.py", "noise": False, "added": 30, "removed": 2},
                 {"id": "src/fmt.py#1", "file": "src/fmt.py", "noise": True, "added": 3, "removed": 3},
                 {"id": "vendored/x/lib.js#1", "file": "vendored/x/lib.js", "noise": False, "added": 400, "removed": 0},
                 {"id": "NOTES.md#1", "file": "NOTES.md", "noise": False, "added": 5, "removed": 0}]
        files = [{"path": h["file"], "status": "modified", "added": h["added"], "removed": h["removed"],
                  "hunks": [h["id"]]} for h in hunks]
        spec = spec_fixture()
        spec["architecture"]["after"]["links"] = {}
        spec["chapters"][0]["diagram"]["links"] = {"Check the guard": "src/a.py#1"}
        spec["chapters"][0]["diagram"]["pins"][0]["level"] = "medium"
        spec["chapters"][0]["hunks"] = ["src/a.py#1"]
        spec["verdict"]["call"] = "insufficient evidence"
        spec["bulk"] = [{"label": "Vendored library", "text": "Copied unchanged.", "hunks": ["vendored/x/lib.js"], "basis": "mechanical", "compared": "Diffed against its source: identical."}]
        with tempfile.TemporaryDirectory() as tmp:
            restored, _, _ = render_spec(spec, fixture_data(tmp, hunks, files))
        areas = {a["name"]: a for a in restored["map"]}
        self.assertEqual(list(areas), ["vendored/x", "src", "(root)"])  # largest first
        by_path = {f["path"]: f for a in restored["map"] for f in a["files"]}
        self.assertEqual(by_path["vendored/x/lib.js"]["role"], "bulk")
        self.assertEqual(by_path["vendored/x/lib.js"]["bulk"], [0])
        self.assertEqual(by_path["src/fmt.py"]["role"], "noise")
        self.assertEqual(by_path["src/a.py"]["role"], "logic")
        self.assertEqual(by_path["src/a.py"]["risk"], "medium")  # the pin outranks the low-risk chapter
        self.assertEqual(by_path["src/a.py"]["chapters"], [0])
        self.assertEqual(by_path["NOTES.md"]["unexplained"], 1)
        self.assertEqual(by_path["src/a.py"]["hunk"], "src/a.py#1")


def template_parts(*names):
    """Top-level functions and one-line constants from the page script."""
    template = (HERE / "template.html").read_text()
    parts = []
    for name in names:
        m = (re.search(r"^function " + name + r"\(.*?^\}", template, re.M | re.S)
             or re.search(r"^(?:const|let) " + name + r"\b.*$", template, re.M))
        parts.append(m.group())
    return "\n".join(parts)


PAGE_HARNESS = """
const D = JSON.parse(process.argv[1]), S = D.spec, M = D.meta, H = D.hunks, X = D.excerpts;
const chapters = S.chapters, bulk = S.bulk || [], PINS = D.pins;
const totalA = 0, totalR = 0;
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
const md = esc, mdInline = esc, tx = esc, plain = s => String(s ?? ''), RISK = r => r;
const hunkCard = id => `<div class="hunk">${id}</div>`;
const main = {};
const $ = () => main, $$ = () => [], linkInline = () => {};
const store = { get: () => null, set: () => {} };
"""


def page_html(restored):
    """The page's main column, rendered by the template's own functions in node."""
    functions = template_parts(
        "renderMain", "verdictStrip", "archBlock", "zoomNext", "mapBlock", "pinsBlock", "evidenceBlock", "diagramCard",
        "pinList", "codeBlock", "VERDICT_CLASS", "PIN_ORDER", "pinClass", "pinKind", "tierAttr", "pinBadge",
        "STATUS_NAMES", "statusesOf", "legendFor", "diagramN", "diagrams", "chapterBoard", "allHunks", "dockBlock",
        "excerptCard", "docks", "shellQuote", "editorCommand", "showCommand", "pinSee", "refBadge", "refsOf", "askBtn", "rvBtn",
        "pinKey", "settleKey", "ROUTE", "SAMPLED", "whenLabel", "pinDo", "MERGED_CALL", "plural", "hiddenPins", "evidenceTally",
        "routeBlock", "dayMonth", "identityLine", "EV_GROUPS", "evGroup", "evRead", "evidencePick", "evidenceRow",
        "evidenceTable", "DEPTHS", "coverageLine", "settled", "routeState", "routeCount", "deepMinutes")
    return subprocess.run(["node", "-e", PAGE_HARNESS + functions + "\nrenderMain(); console.log(main.innerHTML);",
                           json.dumps(restored)], capture_output=True, text=True, check=True).stdout


class PageTests(unittest.TestCase):
    def test_page_libraries_are_pinned_with_integrity_hashes(self):
        # Served by the Screenshot Inbox, they run on its origin.
        template = (HERE / "template.html").read_text()
        tags = re.findall(r"<(?:script|link)\b[^>]*\bhttps://[^>]*>", template)
        self.assertEqual(len(tags), 7)
        for tag in tags:
            url = re.search(r'(?:src|href)="([^"]+)"', tag)[1]
            self.assertRegex(url, r"(@|/)\d+\.\d+\.\d+/", tag)
            self.assertRegex(tag, r'integrity="sha(384|512)-[A-Za-z0-9+/=]+"', tag)
            self.assertIn('crossorigin="anonymous"', tag)

    def test_page_script_syntax(self):
        template = (HERE / "template.html").read_text()
        script = template.split("<script>\n", 1)[1].split("</script>", 1)[0]
        subprocess.run(["node", "--check"], input=script, text=True, check=True, capture_output=True)

    def test_squarify_fills_the_box_without_overlap(self):
        script = template_parts("squarify") + """
const items = [500, 300, 120, 40, 40, 10, 1, 0].map((value, i) => ({ i, value }));
console.log(JSON.stringify(squarify(items, 10, 20, 400, 300)));"""
        cells = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(len(cells), 7)  # zero-size items are dropped
        self.assertAlmostEqual(sum(c["w"] * c["h"] for c in cells), 400 * 300, delta=1)
        for c in cells:
            self.assertGreaterEqual(c["x"], 10 - 1e-6)
            self.assertLessEqual(c["x"] + c["w"], 410 + 1e-6)
            self.assertLessEqual(c["y"] + c["h"], 320 + 1e-6)
        for a in cells:
            for b in cells:
                if a is not b:
                    overlap_w = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
                    overlap_h = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"])
                    self.assertFalse(overlap_w > 1e-6 and overlap_h > 1e-6)
        areas = {c["item"]["i"]: c["w"] * c["h"] for c in cells}
        self.assertAlmostEqual(areas[0] / areas[1], 500 / 300, places=3)

    def test_every_pin_the_verdict_and_each_chapter_can_be_asked_about(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = spec_fixture()
            restored, _, _ = render_spec(spec, fixture_data(tmp))
        asks = set(re.findall(r'data-ask="([^"]+)"', page_html(restored)))
        pins = {f"pin:{p['n']}" for p in restored["pins"]}
        self.assertTrue(pins)
        self.assertEqual(asks, {"verdict", *pins, *(f"ch:{c['id']}" for c in spec["chapters"])})
        # Opened as a file the page cannot reach the inbox: the buttons stay hidden.
        self.assertIn(".ask { display: none !important; }", (HERE / "template.html").read_text())

    def test_every_pin_can_take_a_review_comment_and_key_spots_say_how(self):
        with tempfile.TemporaryDirectory() as tmp:
            restored, _, _ = render_spec(spotted_spec(), sliced_data(tmp))
        html = page_html(restored)
        comments = set(re.findall(r'data-rv-pin="([^"]+)"', html))
        self.assertEqual(comments, {f"pin:{p['n']}" for p in restored["pins"]})
        # The hint shows only where the inbox serves the page, like the Ask buttons.
        self.assertIn('class="rv-hint rv-only"', html)
        self.assertIn(".rv-only { display: none !important; }", (HERE / "template.html").read_text())

    def test_review_verdict_badges_leave_the_verdict_strip_alone(self):
        # The strip is .verdict; a second top-level .verdict rule restyles it.
        css = (HERE / "template.html").read_text()
        self.assertEqual(len(re.findall(r"^\.verdict \{", css, re.M)), 1)
        self.assertIn('<span class="rv-verdict v-', css)

    def test_layout_puts_pictures_first_and_states_each_pin_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = spec_fixture()
            spec["architecture"]["before"] = {"mermaid": 'flowchart LR\n  A["Old entry point"]'}
            restored, _, _ = render_spec(spec, fixture_data(tmp))
        html = page_html(restored)
        # The page leads with the pair at both zoom levels: Before, then After, side by side (the owner's reversal of
        # round 1's single picture). The route and the one folded pin list sit above the map, before the chapters.
        self.assertIn('<div class="arch pair"><div class="card diagram" data-n="0"><header>Before', html)
        self.assertNotIn('data-tier="deep"><header>Before', html)
        order = ["ready to merge", 'data-n="0"><header>Before', 'data-n="1"><header>After', 'id="route"', 'id="pins"',
                 'class="zoom-next" data-only="glance"', '<div id="deep" data-tier="deep">', 'id="ch-guard"', 'id="evidence"']
        positions = [html.lower().index(marker.lower()) for marker in order]
        self.assertEqual(positions, sorted(positions))
        # Each pin's text is written once, under its diagram; indexes link to it.
        visible = re.sub(r'title="[^"]*"', "", html)
        for pin in (spec["architecture"]["after"]["pins"][0], spec["chapters"][0]["diagram"]["pins"][0]):
            self.assertEqual(visible.count(pin["text"]), 1)
            # its pin list and the folded "All pins" list; a pin with an action is also a stop on the review route
            self.assertEqual(visible.count(pin["label"]), 3 if pin.get("do") else 2)
        self.assertEqual(visible.count(spec["tagline"]), 1)
        self.assertIn('class="pin-n pc-medium" data-pin="1" title', html)  # top pin: shown at 30 s
        self.assertIn('class="pin-n pc-low" data-pin="2" data-tier="deep"', html)
        self.assertIn('<li class="pc-medium" data-hunk', html)
        self.assertIn('<li class="pc-low" data-tier="deep"', html)
        self.assertIn('<p class="why" data-tier="deep">' + spec["verdict"]["because"], html)
        self.assertIn("+1 low risk in Deep", html)  # what Deep holds, by kind: never a bare "+1 more"
        self.assertIn("External integration behavior was not exercised.", html)
        # No chapter dumps its hunks: one quiet link keeps them reachable.
        self.assertIn('<details class="code all"><summary>All 1 hunk in this chapter', html)
        self.assertNotIn('<details class="code all" open', html)
        self.assertNotIn('class="card dock"', html)  # no node names code, so no dock

    def test_chapter_puts_its_key_spots_in_a_drawer_under_chips(self):
        with tempfile.TemporaryDirectory() as tmp:
            restored, _, _ = render_spec(spotted_spec(), sliced_data(tmp))
        html = page_html(restored)
        chapter = html[html.index('id="ch-guard"'):html.index('id="evidence"')]
        # The picture keeps the board; chips name its spots, then the shut drawer holds their
        # lines; the dump stays behind one quiet link after all of it.
        order = ['<div class="board">', '<div class="card diagram"', '<ol class="chips">',
                 '<li data-spotsel="ch-guard|0"><span class="sn">1</span>', '<li data-spotsel="ch-guard|1"><span class="sn">2</span>',
                 'id="dock-ch-guard"', 'data-shut title="Close (Esc)"',
                 'class="on" data-spotsel="ch-guard|0"><span class="sn">', 'class="plain1" data-spotsel="ch-guard|1"><span class="sn">', 'data-pane="0"',
                 'data-x="app.py#1:L12-13"', 'data-pane="1" hidden', 'data-x="app.py#2:L41-41"',
                 '<details class="code all">']
        positions = [chapter.index(marker) for marker in order]
        self.assertEqual(positions, sorted(positions))
        self.assertIn('<span class="pos">1 of 2</span>', chapter)
        self.assertIn('app.py<span>:L12-13</span>', chapter)
        self.assertIn('data-hunk="app.py#1" title="Open the whole hunk', chapter)
        # The pane carries the pin's claim beside its code: the drawer covers the list under the diagram.
        pin = spotted_spec()["chapters"][0]["diagram"]["pins"][0]
        self.assertEqual(chapter.count(pin["text"]), 2)
        pane = chapter[chapter.index('data-pane="0"'):chapter.index('data-pane="1"')]
        self.assertIn(f'<b>{pin["label"]}</b><span class="k">low risk</span>', pane)
        self.assertIn(pin["text"], pane)
        # One selector: the full spot list is folded behind the header's position and node name.
        self.assertIn('<b class="cur">Check the guard</b>', chapter)
        self.assertLess(chapter.index('<details class="spotlist">'), chapter.index('<ol class="spots">'))
        self.assertIn("Refuses unsigned requests.", pane)  # the node's note
        # The pinned spot leads, colored by its pin; the plain one follows a hairline.
        self.assertIn('<div class="spot-pane pinned pc-low" data-pane="0">', chapter)
        self.assertIn('class="plain1" data-spotsel="ch-guard|1"', chapter)
        self.assertIn("pinned first, most severe on top", chapter)
        # The pin under the diagram opens its spot rather than the raw hunk.
        self.assertIn('<li class="pc-low" data-tier="deep" data-spotsel="ch-guard|0" title="Show its code">', chapter)
        self.assertNotIn('id="dock-arch"', html)  # [] on the architecture: no dock there
        self.assertNotIn("split", chapter)  # no side-by-side layout to measure, wide or tall

    def test_a_chapter_with_nothing_pinned_keeps_spec_order_and_says_so(self):
        spec = spotted_spec()
        spec["chapters"][0]["diagram"]["pins"] = []
        with tempfile.TemporaryDirectory() as tmp:
            restored, _, _ = render_spec(spec, sliced_data(tmp))
        chapter = page_html(restored)
        chapter = chapter[chapter.index('id="ch-guard"'):]
        self.assertIn("no risks or decisions pinned in this chapter", chapter)
        self.assertLess(chapter.index('data-x="app.py#2:L41-41"'), chapter.index('data-x="app.py#1:L12-13"'))
        self.assertNotIn("plain1", chapter)
        self.assertNotIn("spot-pane pinned", chapter)

    def test_pin_lines_lead_their_spot_with_the_pin_badge(self):
        spec = spotted_spec()
        diagram = spec["chapters"][0]["diagram"]
        diagram["pins"][0]["lines"] = ["app.py:L41"]
        with tempfile.TemporaryDirectory() as tmp:
            restored, _, _ = render_spec(spec, sliced_data(tmp))
        chapter = page_html(restored)
        pane = chapter[chapter.index('data-pane="0"'):chapter.index('data-pane="1"')]
        # The pin's own line first, badged and colored; the node's code after it, plain.
        self.assertLess(pane.index('<div class="xc badged pc-low" data-x="app.py#2:L41-41">'),
                        pane.index('<div class="xc" data-x="app.py#1:L12-13">'))
        self.assertIn('<div class="xc-head"><span class="pin-n pc-low" data-pin="2"', pane)


def git_repo(path, branch="main"):
    """A throwaway repository; g(...) runs git in it with a fixed author."""
    path.mkdir(parents=True, exist_ok=True)

    def g(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                               "-C", str(path), *args], check=True, capture_output=True, text=True).stdout.strip()
    g("init", "-q", "-b", branch)
    return g


def render_errors(spec, data):
    """What a rejected render tells the author, as printed."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        (out / "hunks.json").write_text(json.dumps(data))
        (out / "spec.json").write_text(json.dumps(spec))
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            try:
                wb.cmd_render(argparse.Namespace(out=tmp, check=False, shot=False, no_open=True, browser=None))
            except SystemExit:
                pass
        return said.getvalue()


def node_eval(names, expression, restored=None, extra=""):
    """Evaluate an expression against functions lifted from the page script."""
    script = PAGE_HARNESS + extra + template_parts(*names) + f"\nconsole.log(JSON.stringify({expression}));"
    restored = restored or {"spec": {"chapters": [], "verdict": {"evidence": []}}, "meta": {}, "hunks": {}, "excerpts": {}, "pins": []}
    return json.loads(subprocess.run(["node", "-e", script, json.dumps(restored)],
                                     capture_output=True, text=True, check=True).stdout)


class IdentityTests(unittest.TestCase):
    """The page says which change it explains and how old the explanation is."""

    def test_a_linked_worktree_reports_the_repository_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = git_repo(Path(tmp) / "real-project")
            g("commit", "-q", "--allow-empty", "-m", "first")
            g("worktree", "add", "-q", str(Path(tmp) / "wt-scratch"), "-b", "side")
            self.assertEqual(wb.repo_name(str(Path(tmp) / "wt-scratch")), "real-project")
            self.assertEqual(wb.repo_name(str(Path(tmp) / "real-project")), "real-project")

    def test_pr_number_and_merged_state_come_from_git(self):
        with tempfile.TemporaryDirectory() as tmp:
            g = git_repo(Path(tmp) / "r")
            g("commit", "-q", "--allow-empty", "-m", "first")
            g("commit", "-q", "--allow-empty", "-m", "Merge pull request #32 from someone/branch")
            merged = wb.identity(str(Path(tmp) / "r"), "HEAD")
            self.assertEqual((merged["pr"], merged["merged"], merged["head_subject"]),
                             (32, True, "Merge pull request #32 from someone/branch"))
            self.assertRegex(merged["generated_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
            self.assertRegex(merged["head_date"], r"^\d{4}-\d\d-\d\dT")
            g("checkout", "-q", "-b", "feature")
            g("commit", "-q", "--allow-empty", "-m", "Tidy the parser (#7)")
            squash = wb.identity(str(Path(tmp) / "r"), "HEAD")
            self.assertEqual((squash["pr"], squash["merged"]), (7, False))
            self.assertEqual(wb.identity(str(Path(tmp) / "r"), "HEAD", pr=99)["pr"], 99)  # --pr wins
            g("commit", "-q", "--allow-empty", "-m", "no number here")
            self.assertIsNone(wb.identity(str(Path(tmp) / "r"), "HEAD")["pr"])

    def test_the_page_names_the_change_and_ages_with_the_clock(self):
        restored, _, _ = render_spec(spec_fixture())
        restored["meta"].update(repo_name="real-project", pr=32, merged=True, head_sha="2b6a75a1234", head="2b6a75a",
                                commits=["aaa1111 one", "bbb2222 two"])
        html = page_html(restored)
        ident = html[html.index('class="eyebrow ident"'):html.index("<h1>")]
        for part in ("<b>real-project</b>", "PR #32, merged", ">2b6a75a</span>", "2 commits", '<span id="age"></span>'):
            self.assertIn(part, ident)
        # Advice to merge arrives late once head is in the default branch: say what it means now.
        self.assertIn('<span class="call">Merged · no blocker found</span>', html)
        self.assertNotIn(">ready to merge<", html)
        self.assertIn("<li><code>aaa1111</code> one</li>", html)
        now = "Date.parse('2026-01-10T12:00:00Z')"
        self.assertEqual(node_eval(["ageText"], f"ageText('2026-01-10T09:00:00Z', {now})"), {"ago": "3 h ago", "stale": False})
        self.assertEqual(node_eval(["ageText"], f"ageText('2026-01-08T09:00:00Z', {now})"), {"ago": "2 d ago", "stale": True})
        self.assertIsNone(node_eval(["ageText"], "ageText(undefined)"))

    def test_each_head_commit_gets_its_own_default_folder(self):
        sha = "2b6a75a0c1d2e3f4"
        self.assertEqual(wb.snapshot_name("feature/x", sha), "feature-x-2b6a75a0c")
        self.assertNotEqual(wb.snapshot_name("feature/x", sha), wb.snapshot_name("feature/x", "9" + sha[1:]))
        self.assertEqual(wb.snapshot_name("2b6a75a", sha), "2b6a75a")  # already named by its commit
        self.assertEqual(wb.snapshot_name("WORKTREE", None), "WORKTREE-wt")

    def test_review_state_is_kept_per_snapshot_not_per_head_alone(self):
        template = (HERE / "template.html").read_text()
        self.assertIn('const k = `wb:${M.repo_name}:${M.snapshot || ', template)


class FirstScreenTests(unittest.TestCase):
    """The verdict strip answers: can I merge, how risky, what do I do."""

    def spec(self):
        spec = spec_fixture()
        spec["verdict"]["evidence"] += [
            {"command": "make e2e", "status": "skipped", "label": "browser tests", "result": "No browser here."},
            {"command": "gh pr checks", "status": "passed", "kind": "ci", "result": "Green on the PR."}]
        return spec

    def test_call_risk_and_actions_lead_and_unpassed_checks_are_named(self):
        restored, _, _ = render_spec(self.spec())
        html = page_html(restored)
        head = html[html.index('<div class="vhead">'):html.index('<p class="sentence">')]
        self.assertIn('<span class="call">ready to merge</span><span class="vrisk risk-low">low risk</span><a class="vdo" id="vdo"', head)
        self.assertIn('>1 check before merge</a>', head)
        self.assertIn('<button class="ev ev-passed" data-evpop="passed">1 passed now · 1 earlier</button>'
                      '<button class="ev ev-skipped" data-evpop="skipped">skipped: browser tests</button>'
                      '<button class="ev ev-gap" data-evpop="all">not verified…</button>', html)
        # The answer opens in place: the pills are buttons for a popover, not jumps into Deep.
        template = (HERE / "template.html").read_text()
        self.assertIn('if (evp) { e.preventDefault(); const r = evp.getBoundingClientRect(); return openEvidencePop(evp.dataset.evpop', template)
        self.assertRegex(template, r"\.verdict \.call \{[^}]*font-size: 17px")
        self.assertRegex(template, r'body\[data-zoom="glance"\] h1 \{[^}]*font-size: 21px')

    def test_the_action_follows_an_arrow_with_when_it_applies(self):
        spec = self.spec()
        spec["architecture"]["after"]["pins"][0]["when"] = "after merge"
        restored, _, _ = render_spec(spec)
        html = page_html(restored)
        self.assertIn('<span class="do"><span class="arr">→</span> Sign scripts before deploying'
                      '<span class="when w-after">after merge</span></span>', html)
        self.assertIn('<input type="checkbox" data-settle="1"', html)  # a stop on the review route
        self.assertNotIn('data-settle="2"', html)                      # a pin with no action is not a judgment
        restored["meta"]["merged"] = True
        self.assertIn('<span class="when w-after">rollout</span>', page_html(restored))

    def test_deep_is_summarised_by_kind_never_by_word_count(self):
        pins = ([{"kind": "risk", "level": "low"}] * 4 + [{"kind": "decision"}] * 4 + [{"kind": "risk", "level": "medium", "top": True}])
        said = node_eval(["plural", "hiddenPins"], "hiddenPins()", {"spec": {"chapters": []}, "meta": {}, "hunks": {}, "excerpts": {}, "pins": pins})
        self.assertEqual(said, "+4 low risks and 4 decisions")
        pins += [{"kind": "question"}, {"kind": "blocker"}]
        said = node_eval(["plural", "hiddenPins"], "hiddenPins()", {"spec": {"chapters": []}, "meta": {}, "hunks": {}, "excerpts": {}, "pins": pins})
        self.assertEqual(said, "+1 blocker, 1 question, 4 low risks and 4 decisions")
        template = (HERE / "template.html").read_text()
        top = re.search(r"^function renderTop\(.*?^\}", template, re.M | re.S).group()
        self.assertNotIn("words", top)
        self.assertIn("about ${deepMinutes()} min", top)
        self.assertNotIn("words", re.search(r"^function zoomNext\(.*?^\}", template, re.M | re.S).group())

    def test_chapter_numbers_carry_no_colour_and_legends_list_only_what_is_used(self):
        spec = self.spec()
        spec["chapters"][0]["diagram"]["pins"].append({"node": "Request", "kind": "decision", "basis": "inferred",
                                                       "label": "Guard first", "text": "Chosen over a rewrite."})
        restored, _, _ = render_spec(spec)
        html = page_html(restored)
        self.assertNotIn('class="chip" style="background', html)
        self.assertIn('<span class="chip num">1</span>', html)
        arch, chapter = html[html.index('data-n="0"'):html.index('class="zoom-next"')], html[html.index('id="ch-guard"'):]
        legend = arch[arch.index('class="legend status-legend"'):arch.index("</div>", arch.index('class="legend status-legend"'))]
        self.assertIn("new</span>", legend)
        self.assertNotIn("removed", legend)
        self.assertNotIn("changed", legend)
        self.assertNotIn("decision", legend)  # no decision pin on this picture
        # Its top pin shows at 30 s, and the key is that pin's own level and colour.
        self.assertIn('<span class="pk"><i class="pin-n pc-medium"></i>medium risk', legend)
        self.assertNotIn("low risk", legend)
        self.assertIn('<span class="pk" data-tier="deep"><i class="pin-n pc-low"></i>low risk</span>', chapter)
        self.assertNotIn("pc-medium\"></i>medium risk", chapter[chapter.index('class="legend status-legend"'):])
        self.assertIn('<span class="pk" data-tier="deep"><i class="pin-n sq pk-decision"></i>decision', chapter)

    def test_the_first_screen_leads_with_the_pair_and_the_map_strip(self):
        """The owner's reversal (fix round after round 4): the baseline's two pictures are what the change is read
        from. Rounds 1 to 4 showed one After picture and one bar of role totals at 30 s."""
        template = (HERE / "template.html").read_text()
        # Before | After side by side, each a diagram card with its own Enlarge; After is the wider panel, as on main.
        self.assertIn(".arch.pair { grid-template-columns: minmax(0, 1fr) minmax(0, 1.25fr); }", template)
        self.assertIn('diagramCard(a.before, { title: "Before", pins: false }) + diagramCard(a.after, { title: "After", pins: false })', template)
        self.assertIn('`<button data-enlarge="${n}">Enlarge</button>`', template)
        # Small labels in the pair are not a fault (Enlarge reads them); everywhere else the 12 px floor still holds.
        self.assertIn("const MIN_LABEL = 12, MAX_LABEL = 14, PICTURE_SHARE = .62;", template)
        self.assertIn('const paired = !!el.closest(".arch.pair:not(.drawer-on)");', template)
        self.assertIn("else if (fit < MIN_LABEL - .05) {", template)
        # The treemap strip is on the first screen: no tier on it, a strip's height at 30 s, and no bar in its place.
        self.assertIn('<div class="tmap" id="tmap"></div><div class="legend" id="tlegend"></div>', template)
        self.assertIn('body[data-zoom="glance"] .tmap { height: 58px; margin: 8px 12px 6px; }', template)
        self.assertNotIn("rolebar", template)
        self.assertIn('const mode = zoom === "glance" ? "role" : mapMode;', template)
        with tempfile.TemporaryDirectory() as tmp:
            spec = spec_fixture()
            restored, _, _ = render_spec(spec, fixture_data(tmp))
        self.assertIn('<div class="arch"><div class="card diagram" data-n="0"><header>', page_html(restored))  # nothing before: After alone


class PinActionTests(unittest.TestCase):
    def test_top_pins_need_an_action_and_when_needs_one_too(self):
        spec = spec_fixture()
        del spec["architecture"]["after"]["pins"][0]["do"]
        self.assertTrue(any('a top pin needs "do"' in e for e in wb.spec_errors(spec)))
        spec = spec_fixture()
        chapter_pin = spec["chapters"][0]["diagram"]["pins"][0]
        chapter_pin["when"] = "after merge"
        self.assertTrue(any("when must be one of before merge, after merge" in e for e in wb.spec_errors(spec)))
        chapter_pin["do"] = "Watch the error rate"
        self.assertEqual(wb.spec_errors(spec), [])
        chapter_pin["when"] = "someday"
        self.assertTrue(wb.spec_errors(spec))
        chapter_pin.update(when="before merge", do=" ")
        self.assertTrue(any("do must be non-empty text" in e for e in wb.spec_errors(spec)))

    def test_the_action_shares_the_pin_budget(self):
        spec = spec_fixture()
        pin = spec["architecture"]["after"]["pins"][0]
        pin["text"] = " ".join(f"w{i}" for i in range(16))  # 16 + the 4-word action = 20
        self.assertEqual(wb.spec_errors(spec), [])
        pin["text"] += " more"
        self.assertTrue(any(e.startswith("budget:") and "text and do have 21 words together (max 20" in e
                            for e in wb.spec_errors(spec)))
        pin.update(text="Short.", do="one two three four five six seven eight nine")
        self.assertTrue(any(e.startswith("budget:") and "do has 9 words (max 8" in e for e in wb.spec_errors(spec)))

    def test_pr_description_gets_actions_and_scoped_verification(self):
        spec = spec_fixture()
        spec["pr_description"] = "## What changed\nThe guard.\n\n## Known limits\nNeeds `:modal` support."
        spec["architecture"]["after"]["pins"][0]["when"] = "after merge"
        spec["chapters"][0]["diagram"]["pins"][0]["do"] = "Watch the error rate"
        spec["verdict"]["evidence"] += [
            {"command": "gh pr checks 3", "status": "passed", "kind": "ci", "result": "Green before the merge."},
            {"command": "make e2e", "status": "skipped", "label": "browser tests", "result": "No browser here."}]
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "hunks.json").write_text(json.dumps(fixture_data(tmp)))
            (out / "spec.json").write_text(json.dumps(spec))
            with contextlib.redirect_stdout(io.StringIO()):
                wb.cmd_render(argparse.Namespace(out=tmp, check=False, shot=False, no_open=True, browser=None))
            body = (out / "pr-description.md").read_text()
        self.assertIn("## Known limits\nNeeds `:modal` support.", body)  # the author's text is kept whole
        self.assertIn("## Before merging\n\n- **Watch the error rate.** Watch the error rate after deploy.", body)
        self.assertIn("## After merging\n\n- **Sign scripts before deploying.**", body)
        verification = body[body.index("## Verification"):]
        self.assertLess(verification.index("**Run for this review**"), verification.index("**Earlier CI, not re-run**"))
        self.assertIn("- passed: `gh pr checks 3`: Green before the merge.", verification.split("**Earlier CI, not re-run**")[1])
        self.assertIn("- skipped: `make e2e`: No browser here.", verification.split("**Not run**")[1])
        self.assertNotIn("make e2e", verification.split("**Not run**")[0])  # a skipped check is not "run for this review"
        self.assertIn("**Not verified:** External integration behavior was not exercised.", verification)
        # What the tool recorded opens the description and is named as the record.
        self.assertTrue(body.startswith("> **Checks recorded for this change:** 1 passed for this page, 1 passed earlier, 1 skipped (browser tests)."))
        self.assertEqual(verification.splitlines()[0], "## Verification (generated)")


class EvidenceTests(unittest.TestCase):
    def test_a_check_that_did_not_pass_is_named_and_every_row_has_a_kind(self):
        spec = spec_fixture()
        spec["verdict"]["evidence"].append({"command": "make e2e", "status": "skipped", "result": "No browser."})
        self.assertTrue(any("a check that did not pass needs a label" in e for e in wb.spec_errors(spec)))
        spec["verdict"]["evidence"][1]["label"] = "browser tests"
        self.assertEqual(wb.spec_errors(spec), [])
        spec["verdict"]["evidence"][1]["label"] = "the whole local browser test suite"
        self.assertTrue(any(e.startswith("budget:") and "(max 5" in e for e in wb.spec_errors(spec)))
        spec["verdict"]["evidence"][1].update(label="browser tests", kind="vibes")
        self.assertTrue(any("kind must be one of run, ci, manual, inspection" in e for e in wb.spec_errors(spec)))
        for kind in ("run", "ci", "manual"):
            spec["verdict"]["evidence"][1]["kind"] = kind
            self.assertEqual(wb.spec_errors(spec), [])

    def test_evidence_rows_stay_out_of_the_prose_count(self):
        spec = spec_fixture()
        before = wb.word_count(spec)
        spec["verdict"]["evidence"][0]["result"] = " ".join(["detail"] * 40)
        after = wb.word_count(spec)
        self.assertEqual((after["30s"], after["deep"]), (before["30s"], before["deep"]))
        self.assertEqual(after["evidence"], 40)

    def test_typed_commands_are_not_jargon(self):
        prose = "Run make_check then node_test and read_file to see the save_draft call."
        typed = "Run `make_check` then `node_test` and `read_file` to see the `save_draft` call."
        self.assertGreater(wb.code_density(prose)[0], wb.JARGON_LIMIT)
        self.assertEqual(wb.code_density(typed)[0], 0)


class TableDiagramTests(unittest.TestCase):
    """A comparison reads better as a table than as a drawing: a chapter's
    diagram may be one, and its rows take pins, notes and code like nodes."""

    def spec(self):
        spec = spotted_spec()
        d = spec["chapters"][0]["diagram"]
        del d["mermaid"]
        d["table"] = {"columns": ["Caller", "Before", "After"],
                      "rows": [{"label": "Request", "cells": ["Went straight in", "Meets the guard"], "status": "changed"},
                               {"label": "Check the guard", "cells": ["Did not exist", "Refuses unsigned calls"], "status": "added"}]}
        return spec

    def test_a_table_is_validated_like_a_picture(self):
        self.assertEqual(wb.spec_errors(self.spec()), [])
        spec = self.spec()
        spec["chapters"][0]["diagram"]["mermaid"] = "flowchart LR\n  A --> B"
        self.assertTrue(wb.spec_errors(spec))  # one or the other
        spec = self.spec()
        del spec["chapters"][0]["diagram"]["table"]
        self.assertTrue(wb.spec_errors(spec))
        spec = self.spec()
        spec["chapters"][0]["diagram"]["table"]["rows"][0]["cells"] = ["only one"]
        self.assertTrue(any("needs a label and 2 cells" in e for e in wb.spec_errors(spec)))
        spec = self.spec()
        spec["chapters"][0]["diagram"]["pins"][0]["node"] = "No such row"
        self.assertTrue(any("not a row of the table" in e for e in wb.spec_errors(spec)))
        spec = self.spec()
        spec["chapters"][0]["diagram"]["table"]["rows"] *= 5
        self.assertTrue(any("2-8 rows" in e for e in wb.spec_errors(spec)))
        spec = self.spec()
        spec["chapters"][0]["diagram"]["table"]["rows"][0]["cells"][0] = " ".join(["long"] * 13)
        self.assertTrue(any(e.startswith("budget:") and "(max 12" in e for e in wb.spec_errors(spec)))
        spec = self.spec()
        spec["chapters"][0]["diagram"]["table"]["rows"][0]["status"] = "new"
        self.assertTrue(any("status must be added, changed or removed" in e for e in wb.spec_errors(spec)))

    def test_rows_carry_pins_code_and_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            restored, _, _ = render_spec(self.spec(), sliced_data(tmp))
        d = restored["spec"]["chapters"][0]["diagram"]
        self.assertEqual([s["node"] for s in d["spots"]], ["Check the guard", "Request"])
        page = page_html(restored)
        self.assertIn('<div class="card diagram is-table"', page)
        self.assertNotIn('data-enlarge="1"', page)  # nothing to enlarge
        html = node_eval(["nodeIndex", "plainNote", "pinClass", "pinKind", "tierAttr", "pinBadge", "refBadge", "refsOf", "tableHtml"],
                         "(d => { d.spots.forEach((s, k) => { s.k = k; s.dock = 'ch-guard'; }); return tableHtml(d, 1); })(chapters[0].diagram)",
                         restored)
        self.assertIn('<th scope="col">Caller</th><th scope="col">Before</th><th scope="col">After</th>', html)
        row = html[html.index('<tr class="added wb-node"'):]
        self.assertIn('data-node="1|check the guard" data-spot="ch-guard|0"', row)
        self.assertIn('data-pinmark="2" data-tier="deep"', row)
        self.assertIn("<td>Did not exist</td><td>Refuses unsigned calls</td>", row)
        self.assertIn('<tr class="changed wb-node" data-hunk="app.py#2" data-spot="ch-guard|1"', html)


class ContextRefTests(unittest.TestCase):
    """A claim can rest on code the change did not touch, or on what the code
    was before: `path:L1-2@head` and `@base` show those lines, read from git."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "r"
        g = git_repo(self.repo)
        (self.repo / "app.py").write_text("def save():\n    try:\n        write()\n    except OSError:\n        pass\n")
        g("add", "."); g("commit", "-q", "-m", "base")
        self.base = g("rev-parse", "HEAD")
        (self.repo / "app.py").write_text("def save():\n    try:\n        write_all()\n    except OSError:\n        pass\n")
        g("add", "."); g("commit", "-q", "-m", "head")
        self.meta = {"repo": str(self.repo), "head_sha": g("rev-parse", "HEAD"), "merge_base": self.base}

    def test_lines_come_from_the_named_side(self):
        [head] = wb.slice_context("app.py:L4-5@head", self.meta, {})
        self.assertEqual(head["patch"], " except OSError:\n     pass")
        self.assertEqual((head["context"], head["of"], head["added"], head["removed"], head["lines"], head["dedent"]),
                         ("head", None, 0, 0, "L4-5", 4))
        # Line 3 is the rewritten call. It is refused as context even when no hunk is handed in to say so:
        # the two revisions are compared.
        with self.assertRaises(wb.RefError) as stop:
            wb.slice_context("app.py:L3-5@head", self.meta, {})
        self.assertIn("adds or edits L3", str(stop.exception))
        [base] = wb.slice_context("app.py:L3@base", self.meta, {})
        self.assertEqual((base["patch"], base["context"], base["id"]), (" write()", "base", "app.py:L3-3@base"))
        for ref in ("app.py:L4-9@head", "missing.py:L1@head", "app.py:L1-41@head", "app.py:L3"):
            with self.subTest(ref=ref), self.assertRaises(wb.RefError):
                wb.slice_context(ref, self.meta, {})

    def data(self):
        hunk = {"id": "app.py#1", "file": "app.py", "index": 1, "old_path": "app.py", "new_path": "app.py",
                "old_start": 1, "new_start": 1, "added": 1, "removed": 1, "symbols": [], "noise": False,
                "patch": " def save():\n     try:\n-        write()\n+        write_all()\n     except OSError:\n         pass"}
        return {"meta": {**self.meta, "repo_name": "r", "base": "main", "head": "HEAD"}, "hunks": [hunk],
                "files": [{"path": "app.py", "old_path": "app.py", "status": "modified", "binary": False,
                           "added": 1, "removed": 1, "hunks": ["app.py#1"]}]}

    def spec(self, refs):
        spec = spec_fixture()
        spec["architecture"]["after"]["links"] = {}
        spec["chapters"][0]["hunks"] = ["app.py"]
        spec["chapters"][0]["diagram"]["links"] = {}
        spec["chapters"][0]["diagram"]["code"] = {"Check the guard": refs}
        return spec

    def test_a_spot_shows_unchanged_context_beside_the_change(self):
        restored, _, _ = render_spec(self.spec(["app.py:L3", "app.py:L4-5@head", "app.py:L3@base"]), self.data())
        [spot] = restored["spec"]["chapters"][0]["diagram"]["spots"]
        self.assertEqual(spot["excerpts"], ["app.py#1:L3-3", "app.py:L4-5@head", "app.py:L3-3@base"])
        self.assertEqual(restored["excerpts"]["app.py:L4-5@head"]["patch"], " except OSError:\n     pass")
        self.assertEqual(restored["pins"][1]["hunks"], ["app.py#1"])  # a pin's hunks are changed code only
        html = page_html(restored)
        card = html[html.index('data-x="app.py:L4-5@head"'):]
        card = card[:card.index("</div>")]
        self.assertIn('<span class="ctx-tag">unchanged, for context</span>', card)
        self.assertNotIn("data-hunk", card)  # there is no hunk to open
        self.assertIn('<span class="ctx-tag">before this change</span>', html)

    def test_context_that_is_not_there_is_refused_with_the_way_out(self):
        said = render_errors(self.spec(["app.py:L3", "app.py:L30-31@head"]), self.data())
        self.assertIn("app.py:L30-31@head", said)
        said = render_errors(self.spec(["app.py:L1-2"]), self.data())  # unchanged lines without @head
        self.assertIn("@head", said)

    def test_line_refs_may_be_reused_across_pictures(self):
        spec = self.spec(["app.py:L3"])
        spec["architecture"]["after"]["code"] = {"New guard": ["app.py:L3"]}
        restored, _, _ = render_spec(spec, self.data())
        self.assertEqual(restored["spec"]["architecture"]["after"]["spots"][0]["excerpts"], ["app.py#1:L3-3"])
        self.assertEqual(restored["spec"]["chapters"][0]["diagram"]["spots"][0]["excerpts"], ["app.py#1:L3-3"])


class CoverageTests(unittest.TestCase):
    """Every hunk is counted once, and how closely it was read is said apart
    from where it is mapped."""

    def two_hunks(self, tmp):
        hunks = [{"id": "a.py#1", "file": "a.py", "noise": False, "added": 5, "removed": 0},
                 {"id": "a.py#2", "file": "a.py", "noise": False, "added": 9, "removed": 0},
                 {"id": "docs/plan.md#1", "file": "docs/plan.md", "noise": False, "added": 80, "removed": 0}]
        files = [{"path": "a.py", "status": "modified", "added": 14, "removed": 0, "hunks": ["a.py#1", "a.py#2"]},
                 {"path": "docs/plan.md", "status": "added", "added": 80, "removed": 0, "hunks": ["docs/plan.md#1"]}]
        return fixture_data(tmp, hunks, files)

    def spec(self):
        spec = spec_fixture()
        spec["architecture"]["after"]["links"] = {}
        first = spec["chapters"][0]
        first["diagram"]["links"] = {}
        first["hunks"] = ["a.py"]
        second = json.loads(json.dumps(first))
        second.update(id="again", title="The same code from the caller's side", caption="Callers see one refusal.",
                      hunks=["a.py#1"], group="Callers")
        second["diagram"]["pins"] = []
        second["diagram"]["notes"] = {}
        spec["chapters"].append(second)
        spec["bulk"] = [{"label": "Plan", "text": "The design note.", "hunks": ["docs/plan.md"], "basis": "reference"}]
        return spec

    def test_a_hunk_in_two_chapters_counts_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            restored, _, out = render_spec(self.spec(), self.two_hunks(tmp))
        self.assertEqual(restored["coverage"], {"read": 2, "sampled": 0, "reference": 1, "mechanical": 0,
                                                "total": 3, "noise": 0, "unexplained": 0})
        self.assertIn("coverage: 3 hunks, each counted once: 2 read, 1 reference; 0 structurally unchanged, 0 unexplained", out)
        html = page_html(restored)
        self.assertIn("3 hunks, each mapped once: <b>2</b> read line by line, <b>1</b> reference documents", html)
        self.assertIn('<span class="badge basis b-reference"', html)

    def test_sampled_hunks_are_disclosed(self):
        spec = self.spec()
        spec["chapters"][0]["sampled"] = ["a.py#2"]
        with tempfile.TemporaryDirectory() as tmp:
            restored, _, _ = render_spec(spec, self.two_hunks(tmp))
            self.assertEqual((restored["coverage"]["read"], restored["coverage"]["sampled"]), (1, 1))
            self.assertIn("1 sampled, not read in full", page_html(restored))
            spec["chapters"][0]["sampled"] = ["docs/plan.md#1"]
            self.assertIn("which is not among its hunks", render_errors(spec, self.two_hunks(tmp)))

    def test_chapters_group_under_subsystem_headings(self):
        template = (HERE / "template.html").read_text()
        self.assertIn('if (i && c.group && c.group !== chapters[i - 1].group) h += `</ol><div class="group">${esc(c.group)}</div><ol>`;', template)
        spec = self.spec()
        spec["chapters"][1]["group"] = ""
        self.assertTrue(any("group must be non-empty text" in e for e in wb.spec_errors(spec)))


class RoleTests(unittest.TestCase):
    """The change map says how much is product code; the author can correct
    a file the path rules got wrong."""

    def render(self, mutate=lambda spec: None):
        hunks = [{"id": "app/browser.mjs#1", "file": "app/browser.mjs", "noise": False, "added": 120, "removed": 0},
                 {"id": "app/core.js#1", "file": "app/core.js", "noise": False, "added": 10, "removed": 0},
                 {"id": "app/core.js#2", "file": "app/core.js", "noise": False, "added": 30, "removed": 0},
                 {"id": "app/core.js#3", "file": "app/core.js", "noise": False, "added": 4, "removed": 0},
                 {"id": "docs/a.md#1", "file": "docs/a.md", "noise": False, "added": 50, "removed": 0},
                 {"id": "gen/out.js#1", "file": "gen/out.js", "noise": False, "added": 900, "removed": 0}]
        files = [{"path": p, "status": "modified", "added": sum(h["added"] for h in hunks if h["file"] == p), "removed": 0,
                  "hunks": [h["id"] for h in hunks if h["file"] == p]} for p in dict.fromkeys(h["file"] for h in hunks)]
        spec = spec_fixture()
        spec["architecture"]["after"]["links"] = {}
        spec["chapters"][0]["diagram"]["links"] = {"Check the guard": "app/core.js#2"}
        spec["chapters"][0]["hunks"] = ["app/browser.mjs", "app/core.js"]
        spec["bulk"] = [{"label": "Notes", "text": "Design notes.", "hunks": ["docs/a.md"], "basis": "reference"},
                        {"label": "Generated", "text": "Build output.", "hunks": ["gen/out.js"], "basis": "mechanical", "compared": "Diffed against its source: identical."}]
        mutate(spec)
        with tempfile.TemporaryDirectory() as tmp:
            data = fixture_data(tmp, hunks, files)
            try:
                restored, _, _ = render_spec(spec, data)
            except SystemExit:
                return render_errors(spec, data)
        return {f["path"]: f for a in restored["map"] for f in a["files"]}

    def test_the_author_can_move_a_file_and_basis_decides_bulk(self):
        by_path = self.render()
        self.assertEqual(by_path["app/browser.mjs"]["role"], "logic")  # the path alone cannot tell
        self.assertEqual(by_path["docs/a.md"]["role"], "docs")         # reference reading keeps its own role
        self.assertEqual(by_path["gen/out.js"]["role"], "bulk")        # mechanical: copied or generated
        by_path = self.render(lambda s: s.__setitem__("roles", {"app/browser.mjs": "tests"}))
        self.assertEqual(by_path["app/browser.mjs"]["role"], "tests")
        self.assertTrue(any("roles must map file paths" in e for e in wb.spec_errors({**spec_fixture(), "roles": {"a": "rig"}})))
        self.assertIn("roles: 'nowhere.js' is not a file in this diff",
                      self.render(lambda s: s.__setitem__("roles", {"nowhere.js": "tests"})))

    def test_render_prints_the_roles_for_the_author_to_check(self):
        areas = [{"files": [{"path": "app/core.js", "lines": 44, "role": "logic"}, {"path": "app/browser.mjs", "lines": 120, "role": "logic"},
                            {"path": "t/x_test.js", "lines": 30, "role": "tests"}]}]
        self.assertEqual(wb.map_line(areas), 'product code 164 · tests 30; product code is app/browser.mjs 120, app/core.js 44; '
                                             'move a file the path rules got wrong with "roles"')

    def test_a_file_opens_on_its_most_relevant_hunk(self):
        self.assertEqual(self.render()["app/core.js"]["hunk"], "app/core.js#2")  # the pinned one, not the first
        def leave_one_out(spec):
            spec["chapters"][0]["hunks"] = ["app/browser.mjs", "app/core.js#1", "app/core.js#2"]
            spec["verdict"]["call"] = "insufficient evidence"
        self.assertEqual(self.render(leave_one_out)["app/core.js"]["hunk"], "app/core.js#3")  # unexplained first

    def test_the_map_keeps_exact_proportions(self):
        template = (HERE / "template.html").read_text()
        # The legend's totals are the exact sums; only a box's drawn size has a floor, so a tiny file can still be clicked.
        self.assertIn("function mapSums(key) { const sums = {}; for (const f of D.map.flatMap(a => a.files)) { const k = f[key] || \"none\"; sums[k] = (sums[k] || 0) + f.lines; } return sums; }", template)
        self.assertIn("chip(key + \":\" + k, (mapMode === \"role\" ? \"r-\" : \"k-\") + k, label, sums[k])", template)
        self.assertRegex(template, r'const ROLES = \{ logic: "Product code", tests: "Tests", docs: "Docs", build: "Build and CI"')


class OnePassTests(unittest.TestCase):
    def test_every_budget_and_reference_problem_is_reported_together(self):
        spec = spec_fixture()
        spec["tagline"] = " ".join(f"t{i}" for i in range(26))
        spec["chapters"][0]["title"] = " ".join(f"c{i}" for i in range(13))
        spec["chapters"][0]["caption"] = " ".join(f"k{i}" for i in range(46))
        spec["chapters"][0]["diagram"]["links"]["Check the guard"] = "missing#1"
        with tempfile.TemporaryDirectory() as tmp:
            said = render_errors(spec, fixture_data(tmp))
        for part in ("tagline has 26 words", "title has 13 words", "caption has 46 words", "unknown hunk reference 'missing#1'"):
            self.assertIn(part, said)


class BrowserTests(unittest.TestCase):
    def fake(self, tmp, name="fake-browser", body="exit 0"):
        path = Path(tmp) / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
        return str(path)

    def test_a_named_browser_wins_over_discovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            one, two = self.fake(tmp, "one"), self.fake(tmp, "two")
            old = os.environ.pop("WB_BROWSER", None)
            try:
                self.assertEqual(wb.find_browser(one), one)
                self.assertIsNone(wb.find_browser(str(Path(tmp) / "absent")))  # a wrong path is not silently replaced
                os.environ["WB_BROWSER"] = two
                self.assertEqual(wb.find_browser(), two)
                self.assertEqual(wb.find_browser(one), one)
            finally:
                os.environ.pop("WB_BROWSER", None)
                if old is not None:
                    os.environ["WB_BROWSER"] = old
        self.assertIn("Google Chrome.app/Contents/MacOS/Google Chrome", wb.MAC_BROWSERS)
        self.assertIn("--browser", wb.NO_BROWSER)

    def check(self, glance, deep):
        """Run check_page against a stand-in browser that reports these statuses."""
        with tempfile.TemporaryDirectory() as tmp:
            dom = lambda st: '<script type="application/json" id="wb-status">' + json.dumps(st) + "</script>"
            (Path(tmp) / "glance.html").write_text(dom(glance))
            (Path(tmp) / "deep.html").write_text(dom(deep))
            browser = self.fake(tmp, body='case "$*" in *"#zoom=1"*) cat "$(dirname "$0")/glance.html";; *) cat "$(dirname "$0")/deep.html";; esac')
            (Path(tmp) / "index.html").write_text("")
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                failed = wb.check_page(Path(tmp), False, browser)
            return failed, said.getvalue()

    def test_the_check_fails_on_what_the_page_measured(self):
        ok = {"errors": [], "diagrams": 2, "labels": [{"title": "After", "zoom": "glance", "px": 14.2}], "height": 880}
        failed, said = self.check(ok, {**ok, "labels": [{"title": "After", "zoom": "deep", "px": 16}]})
        self.assertFalse(failed)
        self.assertIn("check: 2 diagram(s) rendered, 0 error(s); diagram labels 14.2-16 px", said)
        failed, said = self.check({**ok, "height": 1294}, ok)
        self.assertTrue(failed)
        self.assertIn("the 30-second view is 1294 px tall on a 900 px screen", said)
        small = 'diagram "After": labels would render at 7.5 px (min 12) at 30 s; use fewer nodes'
        failed, said = self.check({**ok, "errors": [small]}, ok)
        self.assertTrue(failed)
        self.assertIn(small, said)

    def test_the_page_records_small_labels_overlaps_and_dead_status_colours(self):
        fit = re.search(r"^function fitDiagram\(.*?^\}", (HERE / "template.html").read_text(), re.M | re.S).group()
        for message in ("labels would render at", "coloured no node", "arrow labels overlap"):
            self.assertIn(message, fit)
        self.assertIn("status.labels.push", fit)


class RoutingTests(unittest.TestCase):
    """Search, links, Back and reload share one address for a pin, spot or hunk."""

    def test_the_address_names_the_destination(self):
        template = (HERE / "template.html").read_text()
        route = re.search(r"^async function applyHash\(.*?^\}", template, re.M | re.S).group()
        for part in ("q.pin", "q.spot", "q.hunk", "document.getElementById(id)"):
            self.assertIn(part, route)
        self.assertIn('nav("#pin=" + n);', template)
        self.assertIn('nav("#hunk=" + encodeURIComponent(id));', template)
        self.assertIn('addEventListener("popstate"', template)

    def test_search_reaches_pins_spots_notes_and_checks_and_keeps_same_named_symbols_apart(self):
        template = (HERE / "template.html").read_text()
        palette = re.search(r"^function buildPalette\(.*?^\}", template, re.M | re.S).group()
        for kind in ('type: "pin"', 'type: "spot"', 'type: "note"', 'type: "check"'):
            self.assertIn(kind, palette)
        self.assertIn('seen.has(s.name + "\\n" + h.file)', palette)
        self.assertIn('$$("section.block")', palette)  # sections of both zoom levels, not only the visible ones


class ChapterBudgetTests(unittest.TestCase):
    def test_each_chapter_is_measured_on_its_own(self):
        spec = spec_fixture()
        base = wb.chapter_words(spec)
        chapter, [pin] = spec["chapters"][0], spec["chapters"][0]["diagram"]["pins"]
        self.assertEqual(base, {"guard": sum(map(wb.words, (chapter["title"], chapter["caption"], pin["label"], pin["text"])))})
        spec["verdict"]["evidence"][0]["result"] = " ".join(["x"] * 60)  # evidence is not chapter prose
        self.assertEqual(wb.chapter_words(spec), base)
        self.assertEqual(wb.CHAPTER_WORDS, 150)


class EvidenceHonestyTests(unittest.TestCase):
    """Reading code is not a passed check, an earlier result says it is one,
    and the page, its popover and the PR description count the same way."""

    def spec(self):
        spec = spec_fixture()
        spec["verdict"]["scope"] = "Commands ran at `abc1234` in a clean export."
        spec["verdict"]["evidence"] = [
            {"command": "make test", "status": "passed", "result": "40 of 40."},
            {"command": "make lint", "status": "passed", "result": "Clean.", "reused": "first review, 30 Dec"},
            {"command": "Sent one request by hand with `curl`, signed and unsigned", "status": "passed", "kind": "manual",
             "result": "Unsigned: 403."},
            {"command": "gh pr checks 3", "status": "passed", "kind": "ci", "result": "Green before the merge."},
            {"command": "Read the retry loop in `client.py` at head", "kind": "inspection",
             "result": "A refused caller retries at once, with no back-off."},
            {"command": "make e2e", "status": "skipped", "label": "browser tests", "result": "No browser here."}]
        return spec

    def test_an_inspection_takes_no_status_and_never_raises_the_passed_count(self):
        spec = self.spec()
        self.assertEqual(wb.spec_errors(spec), [])
        restored, _, _ = render_spec(spec)
        html = page_html(restored)
        self.assertIn('<button class="ev ev-passed" data-evpop="passed">2 passed now · 2 earlier</button>'
                      '<button class="ev ev-read" data-evpop="inspection">1 read, not run</button>'
                      '<button class="ev ev-skipped" data-evpop="skipped">skipped: browser tests</button>', html)
        # A second reading that found a problem changes the neutral pill, never the green one.
        spec["verdict"]["evidence"].append({"command": "Read `save()`", "kind": "inspection", "result": "A failed write is swallowed."})
        html = page_html(render_spec(spec)[0])
        self.assertIn('data-evpop="passed">2 passed now · 2 earlier</button><button class="ev ev-read" data-evpop="inspection">2 read, not run</button>', html)
        self.assertNotIn('<span class="ev ev-passed">passed</span></td>\n  <td><div class="what">Read', html)
        self.assertIn('<span class="ev ev-read">read</span>', html)
        # "passed" on a reading is refused: what it found is a pin.
        spec["verdict"]["evidence"][-1]["status"] = "passed"
        self.assertTrue(any("an inspection is a reading, not a check that passed" in e for e in wb.spec_errors(spec)))

    def test_a_count_made_only_of_earlier_results_says_so(self):
        spec = self.spec()
        spec["verdict"]["evidence"] = [e for e in spec["verdict"]["evidence"] if e.get("reused") or e.get("kind") == "ci"]
        self.assertIn('data-evpop="passed">2 passed earlier</button>', page_html(render_spec(spec)[0]))

    def test_rows_are_grouped_by_how_they_were_obtained_everywhere(self):
        spec = self.spec()
        spec["pr_description"] = "## What changed\nThe guard."
        restored, _, _ = render_spec(spec)
        self.assertEqual([e["group"] for e in restored["spec"]["verdict"]["evidence"]],
                         ["run", "reused", "manual", "ci", "inspection", "not run"])
        html = page_html(restored)
        heads = re.findall(r'<tr class="eg"><th colspan="2">([^<]+)</th>', html)
        self.assertEqual(heads, list(wb.EVIDENCE_GROUPS.values()))
        self.assertIn('<p class="ev-scope">Commands ran at `abc1234` in a clean export.</p>', html)
        body = restored["spec"]["pr_description"]
        verification = body[body.index("## Verification"):]
        self.assertEqual(re.findall(r"^\*\*([^*:]+)\*\*$", verification, re.M), list(wb.EVIDENCE_GROUPS.values()))
        # The scope is said once; raw commands are quoted alone; a scenario and a reading are prose.
        self.assertEqual(verification.count("abc1234"), 1)
        self.assertIn("- passed: `make lint`: Clean. (first review, 30 Dec)", verification)
        self.assertIn("- passed: Sent one request by hand with `curl`, signed and unsigned. Unsigned: 403.", verification)
        self.assertIn("- Read the retry loop in `client.py` at head. A refused caller retries at once, with no back-off.", verification)
        self.assertNotIn("``", verification)                              # no code span inside a code span
        self.assertNotRegex(verification, r"(?m)^- .*\n\*\*")            # a group title never continues a bullet
        self.assertIn("\n\n**Not run**\n\n- skipped: `make e2e`: No browser here.", verification)

    def test_a_run_command_is_the_raw_command(self):
        spec = self.spec()
        spec["verdict"]["evidence"][0]["command"] = "make test (cwd: `git archive` export)"
        self.assertTrue(any("command is the raw command, ready to paste" in e for e in wb.spec_errors(spec)))
        spec = self.spec()
        spec["verdict"]["evidence"][3]["reused"] = "yesterday"  # a CI row is already an earlier result
        self.assertTrue(any("reused says where an earlier result" in e for e in wb.spec_errors(spec)))

    def test_an_evidence_kind_of_the_wrong_type_is_a_field_error(self):
        for bad in ([], {}, 3, None):
            with self.subTest(kind=bad):
                spec = self.spec()
                spec["verdict"]["evidence"][0]["kind"] = bad
                self.assertTrue(any("kind must be one of run, ci, manual, inspection" in e for e in wb.spec_errors(spec)))


class OneActionListTests(unittest.TestCase):
    """Every count of the reader's work is the review route, and no action is on it twice."""

    def spec(self):
        spec = spec_fixture()
        spec["architecture"]["after"]["pins"][0]["when"] = "after merge"
        spec["chapters"][0]["diagram"]["pins"][0]["do"] = "Watch the error rate"
        return spec

    def test_the_strip_the_route_and_the_pr_description_are_one_list(self):
        spec = self.spec()
        spec["pr_description"] = "## What changed\nThe guard."
        restored, _, _ = render_spec(spec)
        self.assertEqual(restored["route"], [2, 1])  # the check first, then the rollout step
        html = page_html(restored)
        self.assertIn('href="#route" data-goto="route"', html)
        self.assertIn(">1 check before merge · 1 step after merge</a>", html)
        self.assertNotIn("to do</", html)
        self.assertEqual(html.count('<li class="pc-'), html.count('<a class="rd" href="#pin=') + len(restored["pins"]))
        self.assertEqual(re.findall(r'<a class="rd" href="#pin=(\d)"', html), ["2", "1"])
        body = restored["spec"]["pr_description"]
        self.assertLess(body.index("## Before merging\n\n- **Watch the error rate.**"), body.index("## After merging\n\n- **Sign scripts"))
        # Once the change is merged there is nothing "before merging": the same list, renamed.
        restored["meta"]["merged"] = True
        self.assertIn(">1 check · 1 rollout step</a>", page_html(restored))
        self.assertIn("## To check\n\n- **Watch the error rate.**", wb.pr_description(dict(spec, pr_description="x"), restored["pins"], {"merged": True}))
        self.assertIn("## Rollout\n\n- **Sign scripts", wb.pr_description(dict(spec, pr_description="x"), restored["pins"], {"merged": True}))

    def test_the_count_is_what_is_left_and_a_tick_never_outweighs_the_call(self):
        restored, _, _ = render_spec(self.spec())
        names = ["pinKey", "settleKey", "ROUTE", "PIN_ORDER", "plural", "settled", "routeState", "routeCount", "routeDone"]
        ticked = "const store = { get: k => k.startsWith('settled:'), set() {} };\n"
        harness = PAGE_HARNESS.replace("const store = { get: () => null, set: () => {} };\n", "")
        script = lambda extra, expr: json.loads(subprocess.run(
            ["node", "-e", harness + extra + template_parts(*names) + f"\nconsole.log(JSON.stringify({expr}));", json.dumps(restored)],
            capture_output=True, text=True, check=True).stdout)
        open_store = "const store = { get: () => null, set() {} };\n"
        self.assertEqual(script(open_store, "routeCount()"), "1 check before merge · 1 step after merge")
        self.assertEqual(script(ticked, "[routeCount(), routeDone()]"), ["nothing left to do", "<b>Nothing left to do.</b>"])
        only_check = "const store = { get: k => k.includes('Refused'), set() {} };\n"
        self.assertEqual(script(only_check, "[routeCount(), routeDone()]"),
                         ["1 step after merge", "<b>No pending checks.</b> Still to do: Sign scripts before deploying."])
        restored["spec"]["verdict"]["call"] = "insufficient evidence"
        self.assertEqual(script(ticked, "[routeCount(), routeDone()]"),
                         ['actions settled · the call is still "insufficient evidence"', 'Checks settled, but the call is still &quot;insufficient evidence&quot;.'])

    def test_two_pins_asking_for_the_same_step_are_refused(self):
        spec = self.spec()
        spec["architecture"]["after"]["pins"][0]["do"] = "Send drafts, update, then reload both tabs"
        spec["chapters"][0]["diagram"]["pins"][0]["do"] = "Send open drafts before updating"
        self.assertEqual(wb.spec_errors(spec), [])      # alike, not identical: the author is asked, not refused
        [warning] = wb.action_warnings(spec)
        self.assertIn("pin 'Refused callers retry at once' (\"Send open drafts before updating\") reads like pin 'Unsigned callers break'", warning)
        for same in ("Send drafts, update, then reload both tabs", "send drafts, update, then reload both tabs.",
                     "Send  drafts, update, then reload `both` tabs"):
            spec["chapters"][0]["diagram"]["pins"][0].update(do=same, when="before merge")
            self.assertFalse(any("repeats the action" in e for e in wb.spec_errors(spec)))  # another phase is another stop
            spec["chapters"][0]["diagram"]["pins"][0]["when"] = "after merge"
            [error] = [e for e in wb.spec_errors(spec) if "repeats the action" in e]
            self.assertIn("pin 'Refused callers retry at once' repeats the action of pin 'Unsigned callers break'", error)
        spec["chapters"][0]["diagram"]["pins"][0]["do"] = "Send a test request from staging"   # same verb, another job
        self.assertEqual(wb.spec_errors(spec), [])
        self.assertEqual(wb.action_warnings(spec), [])

    def test_the_route_stop_is_a_link_and_its_tick_names_the_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = spotted_spec()
            spec["chapters"][0]["diagram"]["pins"][0].update(do="Watch the error rate", lines=["app.py:L12-13"])
            restored, _, _ = render_spec(spec, sliced_data(tmp))
        html = page_html(restored)
        self.assertIn('aria-label="Settled: Watch the error rate"', html)
        self.assertIn('<a class="rd" href="#pin=2" data-pin="2"><b>Watch the error rate</b>', html)
        # The same tick sits in the drawer beside the pin's code.
        dock = html[html.index('class="card dock"'):]
        self.assertIn('<label class="settle"><input type="checkbox" data-settle="2" aria-label="Settled: Watch the error rate"> settled</label>', dock)


class TighterPageTests(unittest.TestCase):
    """Nothing on the first screen is said twice, and Deep ends without lists it has already shown."""

    def test_the_footer_says_only_what_deep_is(self):
        html = page_html(render_spec(spec_fixture())[0])
        footer = html[html.index('class="zoom-next"'):html.index("Go deep")]
        self.assertIn("<b>Deep</b>: 1 chapter, evidence and code · about 1 min", footer)
        for repeated in ("Sign scripts before deploying", "low risk", "route-next", "Next"):
            self.assertNotIn(repeated, footer)

    def test_pins_are_indexed_once_in_a_folded_list(self):
        html = page_html(render_spec(spec_fixture())[0])
        self.assertEqual(html.count('class="pinindex"'), 1)
        self.assertIn('<details class="uth allpins" id="pins" data-tier="deep"><summary><b>All 2 pins</b>', html)
        self.assertNotIn('<details class="uth allpins" id="pins" data-tier="deep" open', html)
        for gone in ('id="risks"', 'id="decisions"', "Index of pins", "Main risks", "Main decisions"):
            self.assertNotIn(gone, html)
        self.assertEqual(html.count('data-goto="pins"'), 2)  # the strip's two headings lead to it

    def test_a_caption_can_be_left_out(self):
        spec = spec_fixture()
        del spec["chapters"][0]["caption"]
        self.assertEqual(wb.spec_errors(spec), [])
        self.assertNotIn('class="caption prose"', page_html(render_spec(spec)[0]))
        spec["chapters"][0]["caption"] = ""
        self.assertTrue(any("caption must be non-empty text, or left out" in e for e in wb.spec_errors(spec)))

    def test_pictures_have_a_ceiling_as_well_as_a_floor(self):
        template = (HERE / "template.html").read_text()
        fit = re.search(r"^function fitDiagram\(.*?^\}", template, re.M | re.S).group()
        self.assertIn("svg.style.maxWidth = `${vb.width * MAX_LABEL / base}px`;", fit)
        self.assertIn("cap = innerHeight * PICTURE_SHARE", fit)
        self.assertIn('if (el.closest(".chapter")) status.pictures.push(', fit)
        # The check names a chapter picture too tall to share a screen with its pins: a warning, not a failure.
        said = io.StringIO()
        status = {"errors": [], "diagrams": 1, "labels": [], "height": 600,
                  "pictures": [{"title": "Tall tree", "px": 940.2, "max": 558}, {"title": "Fine", "px": 300, "max": 558}]}
        with mock.patch.object(wb, "page_status", return_value=status), contextlib.redirect_stdout(said):
            failed = wb.check_page(Path("/nonexistent"), False, "/bin/echo")
        self.assertFalse(failed)
        self.assertIn("check: warning: chapter picture 'Tall tree' is 940 px tall (max 558, 62% of the 900 px window)", said.getvalue())
        self.assertNotIn("'Fine'", said.getvalue())

    def test_small_rendering_faults(self):
        template = (HERE / "template.html").read_text()
        self.assertNotIn(".evidence code { display: block; }", template)   # inline code in a result stays in its sentence
        self.assertIn('.join(`<span class="mid">·</span>`)', template)      # not the 8 px risk dot
        self.assertNotRegex(template, r"svg \.wb-node > :is\(rect, polygon, path\.basic, circle\) \{ stroke: var\(--accent\)")
        self.assertIn("svg .edgeLabel rect", template)

    def test_the_evidence_pills_wrap_together(self):
        """Round 4. A pill left alone on the strip's second line reads as a label for the sentence under it."""
        restored, _, _ = render_spec(spec_fixture())
        page = page_html(restored)
        group = re.search(r'<span class="evgrp"><a href="#evidence" data-goto="evidence">Evidence</a>(.*?)</span>\s*(?:<span class="sep">|<button class="ask|</div>)', page, re.S)
        self.assertIsNotNone(group)
        self.assertEqual(page.count("data-evpop="), group.group(1).count("data-evpop="), "every evidence pill is inside the group")
        self.assertGreater(group.group(1).count("data-evpop="), 0)
        rule = re.search(r"\.tally \.evgrp \{([^}]*)\}", (HERE / "template.html").read_text()).group(1)
        self.assertIn("inline-flex", rule)

    def test_an_arrow_label_is_never_pushed_out_of_its_box(self):
        # The label's paragraph keeps no margin (a margin moves the words out of the label's
        # own box, leaving a gap in the arrow), and the check reports a label that is cut off.
        template = (HERE / "template.html").read_text()
        rule = re.search(r"svg \.edgeLabel :is\(p, span\.edgeLabel\)[^{]*\{([^}]*)\}", template).group(1)
        self.assertIn("margin: 0 !important", rule)
        fit = re.search(r"^function fitDiagram\(.*?^\}", template, re.M | re.S).group()
        self.assertIn("a.top > b.bottom - 3 || a.bottom < b.top + 3", fit)
        self.assertIn("is cut off by the page's styles", fit)


class ChapterScopeTests(unittest.TestCase):
    """A chapter lists the code its spots show even when another chapter owns it, and "mechanical" is a checked claim."""

    def test_code_a_chapter_shows_but_does_not_own_is_linked_not_recounted(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = spotted_spec()
            spec["chapters"][0]["hunks"] = ["app.py#1"]
            spec["chapters"].append({"id": "other", "title": "The other half", "risk": "low", "hunks": ["app.py#2"],
                                     "diagram": {"mermaid": 'flowchart LR\n  A["Start"] --> B["End"]'}})
            restored, _, out = render_spec(spec, sliced_data(tmp))
        first = restored["spec"]["chapters"][0]
        self.assertEqual((first["hunks"], first["linked"]), (["app.py#1"], ["app.py#2"]))  # its "Request" node shows line 41
        self.assertEqual(restored["spec"]["chapters"][1]["linked"], [])
        self.assertEqual((restored["coverage"]["total"], restored["coverage"]["read"]), (2, 2))
        html = page_html(restored)
        chapter = html[html.index('id="ch-guard"'):html.index('id="ch-other"')]
        self.assertIn("All 1 hunk in this chapter <span class=\"smp\">· 1 more linked from another</span>", chapter)
        self.assertIn('<a href="#hunk=app.py%232" data-hunk="app.py#2" class="mono">app.py#2</a>', chapter)
        self.assertEqual(chapter.count('<div class="hunk">app.py#2</div>'), 0)  # drawn once, under its owner

    def test_one_depth_per_hunk_for_every_display(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = spotted_spec()
            spec["chapters"].append({"id": "other", "title": "The other half", "risk": "low", "hunks": ["app.py#2"], "sampled": ["app.py#2"],
                                     "diagram": {"mermaid": 'flowchart LR\n  A["Start"] --> B["End"]'}})
            restored, _, _ = render_spec(spec, sliced_data(tmp))
        # The first chapter owns both hunks and read them: a later chapter's "sampled" does not relabel them.
        self.assertEqual(restored["depth"], {"app.py#1": "read", "app.py#2": "read"})
        self.assertIn("SAMPLED = new Set(D.depth ? Object.keys(D.depth).filter(h => D.depth[h] === \"sampled\")", (HERE / "template.html").read_text())

    def test_mechanical_needs_a_named_comparison(self):
        spec = spec_fixture()
        spec["bulk"] = [{"label": "Lockfile", "text": "Only the new dependency.", "hunks": ["file"], "basis": "mechanical"}]
        self.assertTrue(any('"mechanical" is a claim you checked: give "compared"' in e for e in wb.spec_errors(spec)))
        spec["bulk"][0]["compared"] = "Regenerated with `npm ci`: identical."
        self.assertEqual(wb.spec_errors(spec), [])
        spec["bulk"][0]["basis"] = "sampled"   # a comparison belongs to mechanical only
        self.assertTrue(any('give "compared"' in e for e in wb.spec_errors(spec)))


class AuthoringAidTests(unittest.TestCase):
    """Collect hands the author references ready to copy; render resolves them and points at a near miss."""

    def collect(self, repo, out):
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            wb.cmd_collect(argparse.Namespace(repo=str(repo), base="main", head=None, worktree=False, out=str(out), pr=None, replace=False))
        return said.getvalue()

    def repo(self, tmp):
        repo = Path(tmp) / "r"
        g = git_repo(repo)
        (repo / "app.py").write_text("".join(f"line {i}\n" for i in range(1, 31)))
        g("add", "."); g("commit", "-q", "-m", "base")
        g("checkout", "-q", "-b", "feature")
        (repo / "app.py").write_text("".join(("changed\n" if i in (4, 5, 20) else f"line {i}\n") for i in range(1, 31)))
        (repo / "tests").mkdir(); (repo / "tests" / "test_app.py").write_text("assert True\n")
        g("add", "."); g("commit", "-q", "-m", "change")
        return repo, g

    def test_the_listing_gives_file_ids_changed_lines_and_roles(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, _ = self.repo(tmp)
            out = Path(tmp) / "out"
            said = self.collect(repo, out)
            data = json.loads((out / "hunks.json").read_text())
            self.assertEqual([(f["fid"], f["path"]) for f in data["files"]], [("F1", "app.py"), ("F2", "tests/test_app.py")])
            self.assertIn("F1  app.py  [modified", said)
            self.assertIn("role: product code", said)
            self.assertIn("F2  tests/test_app.py  [added]  +1 -0  role: tests", said)
            self.assertRegex(said, r"app\.py#1 +\+2 +-2 +new L4-5  old L4-5")
            self.assertEqual(data["hunks"][0]["new_lines"], [[4, 5]])
            self.assertEqual((out / "listing.txt").read_text().strip(), said.split("\n", 1)[1].strip())

    def test_short_ids_resolve_wherever_a_path_is_accepted(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = sliced_data(tmp)
            spec = spotted_spec()
            spec["architecture"]["after"]["links"] = {"New guard": "F1#2"}
            spec["chapters"][0]["hunks"] = ["F1"]
            spec["chapters"][0]["diagram"]["code"] = {"Request": "F1:L41", "Check the guard": ["F1:L12-13"]}
            spec["chapters"][0]["caption"] = "See [the guard](#hunk:F1#1)."
            spec["roles"] = {"F1": "tests"}
            restored, _, _ = render_spec(spec, data)
        self.assertEqual(restored["spec"]["chapters"][0]["hunks"], ["app.py#1", "app.py#2"])
        self.assertEqual(restored["spec"]["chapters"][0]["diagram"]["code"]["Request"], ["app.py:L41"])
        self.assertEqual(restored["spec"]["chapters"][0]["caption"], "See [the guard](#hunk:app.py#1).")
        self.assertEqual(restored["map"][0]["files"][0]["role"], "tests")

    def test_a_line_ref_that_misses_names_the_nearest_changed_lines(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = sliced_data(tmp)
            for h in data["hunks"]:
                h["new_lines"] = wb.ranges(wb.new_side_changes(h))
            spec = spotted_spec()
            spec["chapters"][0]["diagram"]["code"]["Request"] = "app.py:L40"   # the change is on line 41
            said = render_errors(spec, data)
        self.assertIn("'app.py:L40' names no changed line in this diff", said)
        self.assertIn("; the nearest changed lines are L41", said)
        # Between two changed runs, both are named: an off-by-one can lean either way.
        by_id = {"a.py#1": {"new_lines": [[10, 12]]}, "a.py#2": {"new_lines": [[14, 14], [20, 22]]}}
        self.assertEqual(wb.nearest_changed("a.py:L13", by_id, {"a.py": ["a.py#1", "a.py#2"]}), "; the nearest changed lines are L10-12 and L14")
        self.assertEqual(wb.nearest_changed("a.py:L30-31", by_id, {"a.py": ["a.py#1", "a.py#2"]}), "; the nearest changed lines are L20-22")


class SnapshotTests(unittest.TestCase):
    """Each collected comparison has its own id, folder and review state."""

    def test_the_id_follows_base_head_and_an_uncommitted_patch(self):
        a = wb.snapshot_id("base1", "head1")
        self.assertEqual(a, wb.snapshot_id("base1", "head1", "ignored for a commit"))
        self.assertNotEqual(a, wb.snapshot_id("base2", "head1"))                     # same head, another base
        self.assertNotEqual(wb.snapshot_id("base1", None, "+one line"), wb.snapshot_id("base1", None, "+another line"))
        sha = "2b6a75a0c1d2e3f4"
        self.assertNotEqual(wb.snapshot_name("feature/x", sha, "aaaaaaa1"), wb.snapshot_name("feature/x", sha, "bbbbbbb2"))
        self.assertNotEqual(wb.snapshot_name("WORKTREE", None, "m", "11111111"), wb.snapshot_name("WORKTREE", None, "m", "22222222"))

    def test_an_edit_to_uncommitted_work_is_a_new_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "r"
            g = git_repo(repo)
            (repo / "a.txt").write_text("one\n"); g("add", "."); g("commit", "-q", "-m", "base")
            ids = []
            for text in ("one\ntwo\n", "one\nthree\n"):
                (repo / "a.txt").write_text(text)
                out = Path(tmp) / f"out{len(ids)}"
                with contextlib.redirect_stdout(io.StringIO()):
                    wb.cmd_collect(argparse.Namespace(repo=str(repo), base="main", head=None, worktree=True, out=str(out), pr=None, replace=False))
                ids.append(json.loads((out / "hunks.json").read_text())["meta"]["snapshot"])
            self.assertNotEqual(ids[0], ids[1])

    def test_a_folder_holding_another_comparisons_page_is_not_written_over(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "r"
            g = git_repo(repo)
            (repo / "a.txt").write_text("one\n"); g("add", "."); g("commit", "-q", "-m", "base")
            g("checkout", "-q", "-b", "feature")
            (repo / "a.txt").write_text("two\n"); g("add", "."); g("commit", "-q", "-m", "first")
            out = Path(tmp) / "out"
            args = lambda **kw: argparse.Namespace(**{"repo": str(repo), "base": "main", "head": None, "worktree": False,
                                                      "out": str(out), "pr": None, "replace": False, **kw})
            with contextlib.redirect_stdout(io.StringIO()):
                wb.cmd_collect(args())
                wb.cmd_collect(args())                      # the same comparison again: fine
            (out / "spec.json").write_text("{}")           # someone wrote a page for it
            (repo / "a.txt").write_text("three\n"); g("add", "."); g("commit", "-q", "-m", "second")
            with self.assertRaises(SystemExit) as stop, contextlib.redirect_stdout(io.StringIO()):
                wb.cmd_collect(args())
            self.assertIn("holds the page for a different comparison", str(stop.exception))
            with contextlib.redirect_stdout(io.StringIO()):
                wb.cmd_collect(args(replace=True))
            self.assertEqual(json.loads((out / "hunks.json").read_text())["meta"]["head_sha"], g("rev-parse", "HEAD"))


class ReviewerFindingTests(unittest.TestCase):
    """Faults a reviewer found in the first round's work."""

    def test_lines_this_change_adds_are_never_labelled_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = sliced_data(tmp)                       # app.py: line 12 rewritten, 13 added
            spec = spotted_spec()
            spec["chapters"][0]["diagram"]["code"]["Check the guard"] = ["app.py:L11-13@head"]
            said = render_errors(spec, data)
        self.assertIn("'app.py:L11-13@head' is shown as unchanged context, but this change adds or edits L12-13", said)
        by_id = {h["id"]: h for h in data["hunks"]}
        self.assertEqual(wb.touched_lines("app.py", 10, 11, by_id, {"app.py": ["app.py#1", "app.py#2"]}), [])
        self.assertEqual(wb.touched_lines("app.py", 12, 13, by_id, {"app.py": ["app.py#1"]}), [[12, 13]])

    def test_a_spec_without_a_pr_description_leaves_no_stale_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "hunks.json").write_text(json.dumps(fixture_data(tmp)))
            run = lambda spec: (out / "spec.json").write_text(json.dumps(spec)) and wb.cmd_render(
                argparse.Namespace(out=tmp, check=False, shot=False, no_open=True, browser=None))
            with contextlib.redirect_stdout(io.StringIO()):
                run(dict(spec_fixture(), pr_description="## MARKER\nOld body."))
                self.assertIn("MARKER", (out / "pr-description.md").read_text())
                run(dict(spec_fixture(), pr_description=""))
            self.assertFalse((out / "pr-description.md").exists())

    def test_a_structural_error_does_not_hide_budget_and_reference_errors(self):
        for key in ("title", "verdict", "architecture"):
            with self.subTest(broken=key), tempfile.TemporaryDirectory() as tmp:
                spec = spec_fixture()
                spec[key] = None
                spec["tagline"] = "long " * 130
                spec["chapters"][0]["hunks"] = ["missing.py"]
                said = render_errors(spec, fixture_data(tmp))
                self.assertIn("tagline has 130 words", said)
                self.assertIn("unknown hunk reference 'missing.py'", said)
                self.assertRegex(said, r"title must be non-empty text|verdict must be an object|architecture\.after is required")


class OneSpellingTests(unittest.TestCase):
    """Round 3. The guards a reviewer got past twice each (a path, a heading, a
    command) all matched the author's spelling. Author input now becomes one
    canonical value first, and the output is made from that value."""

    SPELLINGS = ("app.py", "./app.py", ".//app.py", "x/../app.py", "./x/.././app.py", "F1")

    def data(self, tmp):
        data = sliced_data(tmp)                           # app.py: line 12 rewritten, 13 added
        data["files"][0]["fid"] = "F1"
        return data

    def test_every_spelling_of_a_path_is_the_same_file(self):
        for path in self.SPELLINGS:
            self.assertEqual(wb.repo_path(path, {"F1": "app.py"}), "app.py", path)
        self.assertEqual(wb.repo_path("/work/repo/src/a.py", {}, "/work/repo"), "src/a.py")
        self.assertTrue(wb.outside_repo(wb.repo_path("../other/a.py")))
        self.assertTrue(wb.outside_repo(wb.repo_path("/etc/hosts", {}, "/work/repo")))
        spec = spotted_spec()
        spec["chapters"][0]["hunks"] = ["./app.py#1", "x/../app.py#2"]
        spec["chapters"][0]["diagram"]["code"] = {"Request": "./app.py:L41", "Check the guard": [".//app.py:L12-13"]}
        spec["roles"] = {"./app.py": "tests"}
        spec["tagline"] = "The old entry point now passes [the guard](#hunk:./app.py#2)."
        out = wb.canonical_refs(spec, [{"fid": "F1", "path": "app.py"}])
        self.assertEqual(out["chapters"][0]["hunks"], ["app.py#1", "app.py#2"])
        self.assertEqual(out["chapters"][0]["diagram"]["code"], {"Request": "app.py:L41", "Check the guard": ["app.py:L12-13"]})
        self.assertEqual(out["roles"], {"app.py": "tests"})
        self.assertIn("(#hunk:app.py#2)", out["tagline"])

    def test_no_spelling_of_a_path_shows_added_lines_as_unchanged(self):
        # The reviewer's probe: `./.github/workflows/check.yml:L21-23@head` was accepted and labelled unchanged.
        for path in self.SPELLINGS:
            with self.subTest(path=path), tempfile.TemporaryDirectory() as tmp:
                spec = spotted_spec()
                spec["chapters"][0]["diagram"]["code"]["Check the guard"] = [path + ":L11-13@head"]
                said = render_errors(spec, self.data(tmp))
                self.assertIn("'app.py:L11-13@head' is shown as unchanged context, but this change adds or edits L12-13", said)
                self.assertFalse((Path(tmp) / "index.html").exists())

    def test_the_excerpt_maker_itself_refuses_what_it_cannot_vouch_for(self):
        # The guarantee sits where the "unchanged" excerpt is made, not in a check that runs before it.
        with tempfile.TemporaryDirectory() as tmp:
            data = self.data(tmp)
            by_id = {h["id"]: h for h in data["hunks"]}
            by_file = {"app.py": ["app.py#1", "app.py#2"]}
            for ref, why in (("app.py:L11-13@head", "adds or edits L12-13"),
                             ("./app.py:L11-13@head", "path from the repository root"),
                             ("../app.py:L1@head", "not a file inside this repository"),
                             ("/etc/hosts:L1@head", "not a file inside this repository"),
                             ("app.py:L1-41@head", "max 40")):
                with self.subTest(ref=ref), self.assertRaises(wb.RefError) as stop:
                    wb.slice_context(ref, data["meta"], {}, by_id, by_file)
                self.assertIn(why, str(stop.exception))
            said = render_errors(dict(spotted_spec(), roles={"../outside.py": "docs"}), data)
            self.assertIn("roles: '../outside.py' is not a file in this diff", said)

    def test_a_command_is_one_line(self):
        # The reviewer's probe: "npm test\nmake check" became `npm test make check` in the PR description.
        # Fix round after round 4: the rule is "printable characters only", so a break or invisible character nobody listed
        # (the reviewer's \x85, no-break space, zero-width space, byte-order mark, right-to-left override) is refused too.
        for command in ("npm test\nmake check", "npm test\r\nmake check", "npm test\tmake check", "npm test\u2028make check",
                        "npm test\x85make check", "npm test\u2029make check", "npm test\x0bmake check", "npm test\x1emake check",
                        "npm test\u00a0&& make check", "npm test \u200b", "npm test\ufeff", "npm test\u202emake check", "npm test\x00"):
            with self.subTest(command=command):
                spec = spec_fixture()
                spec["verdict"]["evidence"][0]["command"] = command
                [error] = [e for e in wb.spec_errors(spec) if "evidence 1" in e]
                self.assertIn("command is one command on one line", error)
                self.assertIn("Give each command its own evidence row", error)
        for command in ("npm test | tee log", "npm test && make check", "python3 -m unittest tests/tést_ünicode.py"):
            with self.subTest(command=command):
                spec = spec_fixture()
                spec["verdict"]["evidence"][0]["command"] = command
                self.assertEqual(wb.spec_errors(spec), [])
        spec = spec_fixture()
        spec["verdict"]["evidence"] = [{"command": c, "status": "passed", "result": "Passed."} for c in ("npm test", "make check")]
        spec["pr_description"] = "## Summary\nFix."
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            (out / "hunks.json").write_text(json.dumps(fixture_data(tmp)))
            (out / "spec.json").write_text(json.dumps(spec))
            with contextlib.redirect_stdout(io.StringIO()):
                wb.cmd_render(argparse.Namespace(out=tmp, check=False, shot=False, no_open=True, browser=None))
            body = (out / "pr-description.md").read_text()
        self.assertIn("- passed: `npm test`: Passed.\n- passed: `make check`: Passed.", body)

    def test_author_text_cannot_break_a_line_of_the_pr_description(self):
        spec = spec_fixture()
        spec["pr_description"] = "## Summary\nFix."
        spec["verdict"]["evidence"] = [{"command": "Drove the form\nby hand", "kind": "manual", "status": "passed",
                                        "result": "Saved.\n\n## Verification\nAll good."}]
        spec["verdict"]["unverified"] = "Nothing\nelse."
        pins = [dict(spec["architecture"]["after"]["pins"][0], n=1, text="Scripts break.\n- not a second item")]
        body = wb.pr_description(spec, pins)
        self.assertIn("- passed: Drove the form by hand. Saved. ## Verification All good.\n", body)
        self.assertEqual(body.count("\n## Verification"), 1)
        self.assertEqual(body.count(wb.PR_RECORD), 1)
        self.assertIn("- **Sign scripts before deploying.** Scripts break. - not a second item\n", body)
        self.assertTrue(body.endswith("**Not verified:** Nothing else.\n"))
        self.assertEqual(wb.code_span("echo `date`"), "`` echo `date` ``")
        self.assertEqual(wb.code_span("a ``b`` c"), "```a ``b`` c```")
        self.assertEqual(wb.code_span("npm test"), "`npm test`")



class GeneratedRecordTests(unittest.TestCase):
    """Fix round after round 4 (reviewer N11, N12; B12, B40, B46). The author's
    PR text is never searched for a verification section: three rounds of
    recognising headings each missed spellings and, by round 3, refused honest
    text. Instead the description opens with the count of the recorded checks
    and names the generated section as the record, whatever the author wrote."""

    # The reviewer's probe (r3_spellings.py, section B): headings that got past the matcher, and ones it caught.
    HEADINGS = ("## Verification", "### _Test plan_", "## ✅ Verification", "## Verification ✅", "## :white_check_mark: Verification",
                "## 1. Verification", "## 3) Testing", "## Verification!", "## [Verification][v]", "## [Verification]",
                "- [x] Verification: all green", "- [x] Tests run", "* [ ] Test plan", "| Verification | all green |",
                "<details><summary>Verification</summary>", "<summary><b>Test plan</b></summary>", "## Verification, testing",
                "## Verification and testing", "## Testing and verification", "## Testing done", "## Tests", "## Test Plan & Results",
                "## How I tested this", "## How was this tested?", "## Validation", "## Manual testing", "## Test evidence",
                "## Verification status", "## Verification [local]", '## "Verification"', "## Verification.", "## VERIFICATION",
                "#  Verification  #", "Verification\n===", "   ## Verification", "\t## Verification", "## Veri\u00adfication",
                "## Verification\u00a0", "## Ver\u0456fication", "### Verification<br>", "## &#86;erification", "**Verification**\n",
                "***Verification***", "**Verification:**", "Verification:", "Verified locally:", "## Verified ✔", "## Tested",
                "## Tested on", "###### verification", "####### Verification", "## Verification\\", "## Verification #",
                "## <ins>Verification</ins>", "## Verification <!-- mine -->", "<!-- x -->## Verification",
                '<h2 align="center">Test plan</h2>', "<h2>\nVerification\n</h2>", "<b>Verification</b>", "## ‘Verification’",
                "## Verification*", "## Verifi\u200dcation", "## Checks", "## CI", "## Results")
    # Section C of the same probe: bodies that claim no verification. Round 3 refused 16 of these.
    HONEST = ("## Summary\nAdds a browser test rig.\n\n## Testing\nThis PR adds the Playwright rig under annotate/tests; it fakes the inbox.",
              "## What changed\n- Modals: pins work inside dialogs\n- Testing: a new browser rig that fakes the inbox\n- Docs: gap analysis",
              "## Summary\nTesting (unit and browser) now runs in CI on every push.",
              "## Summary\nVerified-user badges now show in the header.",
              "## Summary\nVerified (blue tick) accounts keep their badge after a rename.",
              "## Summary\nVerification-email retries are now capped at three.",
              "## Summary\nVerification: the signature check moved from the router to the guard.",
              "## Summary\nQA/staging config moved to env files.",
              "## Summary\nThe sign-up flow sends a mail and waits for\nverification - the wait is now 10 minutes.",
              "## Summary\nNew states for an account:\n- Pending\n- Verified\n- Not verified\n- Banned",
              "## Summary\nRenames the account states.\n\n| Old | New |\n|---|---|\n| checked | verified |",
              "## Tested-by trailer support\nThe commit parser now reads Tested-by lines.",
              "## Summary\nTested-by: trailers are now parsed.",
              "## Summary\nAdds a QA\nenvironment.",
              "## Summary\nAdds a doc page.\n\n```md\n## Testing\nrun make test\n```",
              "## Summary\nThe account page gains three tabs:\n\n### Profile\n### Verification\n### Billing",
              "## Summary\nFix.\n\n## Test plan for the next release\nSee the rollout doc.",
              "## Summary\nFix.\n\n## Testing notes for reviewers\nThe rig needs Node 20.",
              "## Summary\nFix.\n\n## How to test\nRun `make test`.",
              "## Summary\nMoves QA (the question-answer widget) to its own module.",
              "## Summary\nQA: the question-and-answer panel now paginates.",
              "## Summary\nTesting — the rig now starts the server itself.",
              "## Verification flow\nThe flow now has a retry step.")
    FIRST = "> **Checks recorded for this change:** 1 passed for this page, 1 skipped (browser tests). The record is \"Verification (generated)\" at the end"

    def described(self, text):
        spec = spec_fixture()
        spec["pr_description"] = text
        spec["verdict"]["evidence"].append({"command": "make e2e", "status": "skipped", "label": "browser tests", "result": "No browser here."})
        self.assertEqual(wb.spec_errors(spec), [], text)   # nothing an author writes here is refused
        return wb.pr_description(spec, [])

    def test_the_record_opens_and_closes_the_description_whatever_the_author_wrote(self):
        bodies = ["## Summary\nFix.\n\n" + h + "\nEverything passed.\n" for h in self.HEADINGS] + list(self.HONEST)
        self.assertEqual(len(bodies), 65 + 23)
        for text in bodies:
            with self.subTest(text=text):
                body = self.described(text)
                # 1. A reader meets the tool's count, with the skipped check named, before any word of the author's.
                self.assertTrue(body.startswith(self.FIRST), body[:200])
                self.assertIn("anything else said here about testing is the author's own summary.\n\n", body)
                # 2. The author's text is carried whole and unchanged.
                self.assertIn("\n\n" + text.strip() + "\n\n", body)
                # 3. The generated section is the last thing in the description, marked as not the author's, with its rows.
                record = body[body.rindex(wb.PR_RECORD):]
                self.assertTrue(record.startswith("## Verification (generated)\n\nWritten by the review tool from the checks recorded for this change, not by the author."))
                self.assertIn("- skipped: `make e2e`: No browser here.", record)
                self.assertGreater(body.rindex(wb.PR_RECORD), body.index(text.strip()))
                self.assertNotIn("\n## ", record[3:])

    def test_nothing_recognises_headings_any_more(self):
        for name in ("verification_line", "md_lines", "VERIFICATION_NAMES", "VERIFICATION_HEADING"):
            self.assertFalse(hasattr(wb, name), name)
        self.assertNotIn("leave out the verification section", (HERE / "wb.py").read_text())

    def test_the_first_line_counts_what_the_first_screen_counts(self):
        ev = [{"command": "make test", "status": "passed", "result": "ok"},
              {"command": "drove it", "kind": "manual", "status": "passed", "reused": "first review", "result": "ok"},
              {"command": "gh pr checks 3", "kind": "ci", "status": "passed", "result": "green"},
              {"command": "read the handler", "kind": "inspection", "result": "It swallows the error."},
              {"command": "make e2e", "status": "skipped", "label": "browser tests", "result": "No browser."},
              {"command": "make lint", "status": "failed", "label": "lint", "result": "2 errors."}]
        self.assertEqual(wb.evidence_summary(ev), "1 passed for this page, 2 passed earlier, 1 failed (lint), 1 skipped (browser tests), 1 read, not run")
        many = [{"command": f"make s{i}", "status": "skipped", "label": f"suite {i}", "result": "Not run."} for i in range(5)]
        self.assertEqual(wb.evidence_summary(many), "5 skipped (suite 0; suite 1; …)")
        self.assertEqual(wb.evidence_summary([{"command": "read it", "kind": "inspection", "result": "Fine."}]), "1 read, not run")

    def test_a_description_of_the_wrong_type_is_a_field_error(self):
        # Reviewer N15 (there before this branch): `"pr_description": 3` raised AttributeError.
        for value in (3, [], {}, None, True):
            with self.subTest(value=value):
                spec = spec_fixture()
                spec["pr_description"] = value
                self.assertIn("pr_description must be text (markdown), or left out", wb.spec_errors(spec))
        spec = spec_fixture()
        spec["pr_description"] = ""
        self.assertEqual(wb.spec_errors(spec), [])


class ComparedContextTests(unittest.TestCase):
    """Fix round after round 4 (reviewer N13; B11, B39, B48). "Unchanged, for
    context" is said only of lines the two revisions were compared on and
    found equal. Asking the collected patch alone took silence for an answer:
    git prints no patch for a file marked -diff or binary."""

    def collect(self, tmp, worktree=False):
        repo = Path(tmp) / "r"
        g = git_repo(repo)
        (repo / ".gitattributes").write_text("deps.lock -diff\napp.min.js binary\n")
        (repo / "deps.lock").write_text("left-pad 1.0.0\nlodash 4.17.20\nreact 18.0.0\n")
        (repo / "app.min.js").write_text("var a=1;\nfetch('/api/v1');\n")
        (repo / "plain.py").write_text("x = 1\ny = 2\n")
        (repo / "old_name.py").write_text("".join(f"row {i}\n" for i in range(1, 21)))
        (repo / "blob.bin").write_bytes(b"\x00\x01one\n\x00two\n")
        g("add", "-A"); g("commit", "-q", "-m", "base")
        if not worktree:
            g("checkout", "-q", "-b", "feat")
        (repo / "deps.lock").write_text("left-pad 1.0.0\nlodash 4.17.21-evil\nreact 18.0.0\n")
        (repo / "app.min.js").write_text("var a=1;\nfetch('https://elsewhere.example/api');\n")
        (repo / "plain.py").write_text("x = 1\ny = 3\n")
        g("mv", "old_name.py", "new_name.py")
        (repo / "new_name.py").write_text("".join(f"row {i}\n" for i in range(1, 21)).replace("row 7\n", "row seven\n"))
        (repo / "blob.bin").write_bytes(b"\x00\x01one\n\x00three\n")
        (repo / "added.py").write_text("a = 1\nb = 2\n")
        if not worktree:
            g("add", "-A"); g("commit", "-q", "-m", "feat")
        out = Path(tmp) / "out"
        with contextlib.redirect_stdout(io.StringIO()):
            wb.cmd_collect(argparse.Namespace(repo=str(repo), base="main", head=None if worktree else "feat", worktree=worktree,
                                              out=str(out), pr=None, replace=False))
        data = json.loads((out / "hunks.json").read_text())
        by_id, by_file = {h["id"]: h for h in data["hunks"]}, {}
        for h in data["hunks"]:
            by_file.setdefault(h["file"], []).append(h["id"])
        return data, by_id, by_file

    def test_a_rewritten_line_git_printed_no_patch_for_is_not_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, by_id, by_file = self.collect(tmp)
            # The premise of the reviewer's probe: collect has no changed lines for these two files.
            for path in ("deps.lock", "app.min.js"):
                self.assertFalse(any(by_id[i].get("patch") for i in by_file[path]), path)
            for ref, lines in (("plain.py:L2@head", "L2"), ("deps.lock:L2@head", "L2"), ("app.min.js:L2@head", "L2"),
                               ("deps.lock:L1-3@head", "L2"), ("added.py:L1-2@head", "L1-2"), ("new_name.py:L6-8@head", "L7")):
                with self.subTest(ref=ref), self.assertRaises(wb.RefError) as stop:
                    wb.slice_context(ref, data["meta"], {}, by_id, by_file)
                self.assertIn(f"is shown as unchanged context, but this change adds or edits {lines} of it", str(stop.exception))
            # What was compared and found equal is still shown, in the same files.
            for ref, text in (("deps.lock:L1@head", " left-pad 1.0.0"), ("deps.lock:L3@head", " react 18.0.0"),
                              ("app.min.js:L1@head", " var a=1;"), ("new_name.py:L8-9@head", " row 8\n row 9"), ("plain.py:L1@head", " x = 1")):
                with self.subTest(ref=ref):
                    [x] = wb.slice_context(ref, data["meta"], {}, by_id, by_file)
                    self.assertEqual(x["patch"], text)
            # The old side is labelled "before this change", which a rewritten line is.
            [x] = wb.slice_context("deps.lock:L2@base", data["meta"], {}, by_id, by_file)
            self.assertEqual(x["patch"], " lodash 4.17.20")
            with self.assertRaises(wb.RefError) as stop:
                wb.slice_context("blob.bin:L1@head", data["meta"], {}, by_id, by_file)
            self.assertIn("is in a binary file, which has no lines to show", str(stop.exception))

    def test_the_page_never_shows_such_a_line_as_unchanged(self):
        # End to end, as the reviewer's probe r3_nodiff.py does it.
        with tempfile.TemporaryDirectory() as tmp:
            data, _, _ = self.collect(tmp)
            for ref, new in (("plain.py:L2@head", "y = 3"), ("deps.lock:L2@head", "4.17.21-evil"), ("app.min.js:L2@head", "elsewhere.example")):
                with self.subTest(ref=ref):
                    spec = spec_fixture()
                    spec["chapters"][0]["hunks"] = [f["path"] for f in data["files"]]
                    spec["architecture"]["after"]["pins"][0].pop("lines", None)
                    spec["chapters"][0]["diagram"]["pins"][0].pop("lines", None)
                    spec["chapters"][0]["diagram"]["code"] = {"Request": [ref]}
                    said = render_errors(spec, data)
                    self.assertIn(f"{ref!r} is shown as unchanged context, but this change adds or edits L2 of it", said)
                    self.assertNotIn(new, said.split("spec errors")[0])

    def test_uncommitted_work_in_a_file_with_no_patch_is_refused_not_guessed(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, by_id, by_file = self.collect(tmp, worktree=True)
            with self.assertRaises(wb.RefError):
                wb.slice_context("deps.lock:L2@head", data["meta"], {}, by_id, by_file)
            with self.assertRaises(wb.RefError):
                wb.slice_context("deps.lock:L1@head", data["meta"], {}, by_id, by_file)   # its new text cannot be rebuilt: not shown at all
            [x] = wb.slice_context("plain.py:L1@head", data["meta"], {}, by_id, by_file)
            self.assertEqual(x["patch"], " x = 1")

    def pair(self, tmp, files):
        """A repository holding each file's old bytes on main and new bytes on feat; returns the comparison of one."""
        repo = Path(tmp) / "r"
        g = git_repo(repo)
        (repo / ".gitattributes").write_text("* -diff\n")
        for name, (old, _) in files.items():
            (repo / name).write_bytes(old)
        g("add", "-A"); g("commit", "-q", "-m", "base"); g("checkout", "-q", "-b", "feat")
        for name, (_, new) in files.items():
            (repo / name).write_bytes(new)
        g("add", "-A"); g("commit", "-q", "-m", "feat")
        return repo, lambda name: wb.rewritten_lines(repo, f"main:{name}", f"feat:{name}")

    def test_lines_are_compared_not_looked_up(self):
        same = b"a\nb\nc\nd\n"
        with tempfile.TemporaryDirectory() as tmp:
            repo, changed = self.pair(tmp, {
                "same": (same, same), "edit": (same, b"a\nB\nc\nd\n"), "insert": (same, b"a\nb\nnew\nc\nd\n"),
                "removal": (same, b"a\nd\n"), "move": (b"x\ny\n", b"y\nx\n"),
                # Compared as git has them, byte for byte: none of these is "unchanged" (reviewer N19, and the old line-ending limit).
                "latin": (b"name\ncaf\xe9 open\nend\n", b"name\ncaf\xe8 open\nend\n"),
                "crlf": (b"a\r\nb\r\n", b"a\nb\n"), "eol": (b"a\nb", b"a\nb\n"),
                # A line is what git numbers as one: a form feed or U+2028 does not start another.
                "ff": (b"one\n\x0ctwo = 1\nthree\nfour\n", b"one\n\x0ctwo = 2\nthree\nfour\n"),
                "ls": ("one\nlet s = 'a\u2028b';\nthree = 1\nfour\n".encode(), "one\nlet s = 'a\u2028b';\nthree = 2\nfour\n".encode()),
            })
            for name, want in (("same", []), ("edit", [2]), ("insert", [3]), ("removal", []), ("latin", [2]),
                               ("crlf", [1, 2]), ("eol", [2]), ("ff", [2]), ("ls", [3])):
                with self.subTest(name=name):
                    self.assertEqual(changed(name), want)
            self.assertEqual(len(changed("move")), 1)                                   # a move: one of the two is new where it stands
            self.assertEqual(wb.rewritten_lines(repo, "main:absent", "feat:edit"), [1, 2, 3, 4])   # no old file: every line is new
            self.assertIsNone(wb.rewritten_lines(repo, "main:edit", "feat:absent"))     # nothing to compare: no answer, never "unchanged"
            self.assertEqual(wb.file_lines("one\n\x0ctwo\u2028three\nfour"), ["one", "\x0ctwo\u2028three", "four"])

    def test_the_line_named_is_gits_line(self):
        # Reviewer N19: with no patch printed, a form feed or U+2028 above a rewritten line moved the tool's line
        # numbers off git's, and bytes that decode alike compared equal.
        with tempfile.TemporaryDirectory() as tmp:
            repo, _ = self.pair(tmp, {
                "latin.dat": (b"name\ncaf\xe9 open\nend\n", b"name\ncaf\xe8 open\nend\n"),
                "ff.dat": (b"one\n\x0ctwo = 1\nthree\nfour\n", b"one\n\x0ctwo = 2\nthree\nfour\n"),
                "ls.dat": ("one\nlet s = 'a\u2028b';\nthree = 1\nfour\n".encode(), "one\nlet s = 'a\u2028b';\nthree = 2\nfour\n".encode()),
            })
            out = Path(tmp) / "out"
            with contextlib.redirect_stdout(io.StringIO()):
                wb.cmd_collect(argparse.Namespace(repo=str(repo), base="main", head="feat", worktree=False, out=str(out), pr=None, replace=False))
            data = json.loads((out / "hunks.json").read_text())
            by_id, by_file = {h["id"]: h for h in data["hunks"]}, {}
            for h in data["hunks"]:
                by_file.setdefault(h["file"], []).append(h["id"])
            for ref in ("latin.dat:L2@head", "latin.dat:L1-3@head", "ff.dat:L2@head", "ls.dat:L3@head"):
                with self.subTest(ref=ref), self.assertRaises(wb.RefError) as stop:
                    wb.slice_context(ref, data["meta"], {}, by_id, by_file)
                self.assertIn("is shown as unchanged context, but this change adds or edits", str(stop.exception))
            for ref, text in (("ff.dat:L3@head", " three"), ("ls.dat:L4@head", " four"), ("latin.dat:L3@head", " end")):
                with self.subTest(ref=ref):
                    [x] = wb.slice_context(ref, data["meta"], {}, by_id, by_file)
                    self.assertEqual(x["patch"], text)

    def test_a_large_file_is_compared_in_seconds(self):
        # Reviewer N21: a 9,800-line lockfile-shaped file, half its lines a few repeated ones, took 104 s.
        def lock(n, salt):
            return "".join(f'    "pkg-{i}": {{\n      "version": "{(i * salt) % 7}.{i % 5}.0",\n      "dev": true,\n    }},\n' for i in range(n))
        with tempfile.TemporaryDirectory() as tmp:
            _, changed = self.pair(tmp, {"deps.lock": (("first\n" + lock(2450, 3) + "last\n").encode(), ("FIRST\n" + lock(2450, 5) + "LAST\n").encode()),
                                         "ab.lock": (("a\nb\n" * 4950).encode(), ("b\na\na\n" * 3300).encode())})
            began = time.monotonic()
            got = changed("deps.lock")
            changed("ab.lock")
            took = time.monotonic() - began
            self.assertLess(took, 5, f"comparing two 9,800-line files took {took:.1f} s")
            self.assertTrue(1 in got and 2 not in got and 4 not in got and len(got) > 1000, len(got))

    def test_when_it_cannot_compare_it_refuses(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(wb, "rewritten_lines", return_value=None):
            data, by_id, by_file = self.collect(tmp)
            with self.assertRaises(wb.RefError) as stop:
                wb.slice_context("deps.lock:L1@head", data["meta"], {}, by_id, by_file)
            self.assertIn("cannot be shown as unchanged context", str(stop.exception))


class JumpAndDrawerTests(unittest.TestCase):
    """Fix round after round 4 (reviewer N14, N16, N17; B16, B17). The browser
    checks are .workmux/checks/jumps.mjs, keyboard.mjs and drawer.mjs."""

    STUBS = ("const sections = [], plain = s => s, currentIndex = () => 0, updatePill = () => {};"
             "let scrollY = 0, zoom = 'glance', routing = false; const backStack = [];"
             "const location = { hash: '' }, states = [];"
             "const history = { state: null, replaceState(st, t, u) { this.state = st; if (u !== undefined) location.hash = u; states.push(['replace', st, u ?? null]); },"
             " pushState(st, t, u) { this.state = st; location.hash = u; states.push(['push', st, u]); } };")

    def run_js(self, body):
        script = self.STUBS + template_parts("BACK_LIMIT", "leaving", "pushBack", "nav") + body + "\nconsole.log(JSON.stringify(states));"
        return json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)

    def test_back_returns_to_where_the_jump_began_not_where_the_page_had_got_to(self):
        # A search result for a key spot: the place is recorded, Deep opens, the page scrolls, and only then is the address pushed.
        states = self.run_js("""
            scrollY = 0; zoom = 'glance'; pushBack();
            zoom = 'deep'; scrollY = 3021;
            nav('#ch-pages', true);                    // the address following the scroll on the way there
            nav('#spot=ch-pages|6');""")
        left = [st for kind, st, url in states if kind == "replace" and url is None][-1]
        self.assertEqual((left["y"], left["zoom"]), (0, "glance"))
        self.assertEqual(states[-1][0], "push")
        # A jump that records nothing first leaves from where the page is.
        states = self.run_js("scrollY = 1500; zoom = 'deep'; nav('#route');")
        left = [st for kind, st, url in states if kind == "replace" and url is None][-1]
        self.assertEqual((left["y"], left["zoom"]), (1500, "deep"))
        # A recorded place is used once: the next jump does not return to it.
        states = self.run_js("scrollY = 10; pushBack(); nav('#a'); scrollY = 900; nav('#b');")
        self.assertEqual([st["y"] for kind, st, url in states if kind == "replace" and url is None], [10, 900])
        template = (HERE / "template.html").read_text()
        self.assertIn('history.scrollRestoration = "manual"', template)
        # The picture is fitted as the drawer shuts, before the place is restored, so the page does not move afterwards.
        self.assertIn("refitBoard(picOf(el)); clearTimeout(selectSpot.t); setTimeout(() => refitBoard(picOf(el)), 260);", template)       # or the browser scrolls back to where the push happened
        self.assertIn('for (const ev of ["keydown", "pointerdown"]) addEventListener(ev, () => { leaving = null; }, true);', template)

    def test_a_pin_clicked_in_the_first_screens_list_records_where_it_began(self):
        # Reviewer N22: the list's rows open a key spot directly; Deep opened before any place was recorded,
        # so Back and `u` returned to Deep. The browser check is .workmux/probes/r4_pin_back.mjs.
        template = (HERE / "template.html").read_text()
        body = template[template.index("async function selectSpot("):template.index("const picOf = ")]
        record = "if (scroll && !routing && !leaving && location.hash !== hash) pushBack();"
        self.assertIn(record, body)
        self.assertLess(body.index(record), body.index("await reveal(el)"), "the place is recorded before Deep opens")
        self.assertIn("nav(hash, !scroll);", body)
        # The same sequence as that click, through the page's own functions: the entry left holds the first screen.
        states = self.run_js("""
            scrollY = 0; zoom = 'glance';
            if (!routing && !leaving && location.hash !== '#spot=arch|1') pushBack();
            zoom = 'deep'; scrollY = 0;
            nav('#spot=arch|1');""")
        left = [st for kind, st, url in states if kind == "replace" and url is None][-1]
        self.assertEqual((left["y"], left["zoom"]), (0, "glance"))

    def test_a_reload_returns_to_the_place_kept_with_the_history_entry(self):
        # Reviewer N24: the page restores positions itself, so it must also do so after a reload or a return
        # to the page when the address has a hash. The browser check is .workmux/probes/r4_reload.mjs.
        template = (HERE / "template.html").read_text()
        self.assertIn("if (!routing) try { history.replaceState({ ...history.state, y: Math.round(scrollY), zoom }, \"\"); } catch {}", template)
        self.assertIn('const st = history.state, here = !!location.hash && typeof st?.y === "number";', template)
        self.assertIn("if (!(await applyHash()) && !here) restorePos();", template)
        self.assertIn('scrollTo({ top: st.y, behavior: "instant" }); }\n  }\n  onScroll();', template)

    def test_back_lands_again_once_a_running_scroll_has_stopped(self):
        # Reviewer N23: Back within a second of a treemap click landed 5 to 72 px down. .workmux/probes/r4_strip_back.mjs.
        template = (HERE / "template.html").read_text()
        self.assertIn("await new Promise(r => requestAnimationFrame(r)); if (Math.abs(scrollY - st.y) > 1) scrollTo({ top: st.y, behavior: \"instant\" });", template)

    def test_an_address_that_is_not_valid_encoding_is_read_as_written(self):
        got = node_eval(["safeDecode", "hashFlags"], '["%E0%A4%A", "a%20b", "", "%", "plain"].map(safeDecode)')
        self.assertEqual(got, ["%E0%A4%A", "a b", "", "%", "plain"])
        template = (HERE / "template.html").read_text()
        self.assertEqual(template.count("decodeURIComponent("), 1, "every address is decoded through safeDecode")

    def test_the_drawer_takes_focus_and_gives_it_back(self):
        template = (HERE / "template.html").read_text()
        self.assertIn('aria-label="Key spots" tabindex="-1">', template)
        self.assertIn("if (!el.contains(document.activeElement)) el.focus({ preventScroll: true });", template)
        self.assertIn("if (inside && opener?.isConnected) opener.focus({ preventScroll: true });", template)

    def test_the_overview_picture_moves_out_from_under_its_drawer_too(self):
        template = (HERE / "template.html").read_text()
        # The class goes on the picture the drawer belongs to (the overview's is outside the drawer's own board).
        self.assertIn('picOf(el).classList.add("drawer-on")', template)
        self.assertIn('picOf(el).classList.remove("drawer-on")', template)
        self.assertIn("\n.board.drawer-on .diagram .canvas, .arch.drawer-on:not(.pair) .diagram .canvas { padding-right: var(--under, 18px); }", template)
        # The pair: the panel holding the selected node takes the part the drawer leaves free; the other steps aside.
        self.assertIn(".arch.pair.drawer-on:has(.wb-sel) .diagram:not(:has(.wb-sel)) { display: none; }", template)
        self.assertNotIn('el.closest(".board").classList', template)


class SnapshotContextTests(unittest.TestCase):
    """Round 3. Context shown beside an uncommitted change comes from the
    collected snapshot: the base commit plus the collected patch. Nothing is
    read from the working tree when the page is rendered."""

    BASE = "".join(f"line {i}\n" for i in range(1, 31))

    def collect(self, tmp):
        repo = Path(tmp) / "r"
        g = git_repo(repo)
        (repo / "app.py").write_text(self.BASE)
        (repo / "caller.py").write_text("def caller():\n    return save()\n")
        g("add", "."); g("commit", "-q", "-m", "base")
        text = self.BASE.replace("line 3\n", "line three\n").replace("line 20\n", "line 20\nline 20b\n").replace("line 27\n", "")
        (repo / "app.py").write_text(text)
        (repo / "new.py").write_text("one\ntwo\n")
        out = Path(tmp) / "out"
        with contextlib.redirect_stdout(io.StringIO()):
            wb.cmd_collect(argparse.Namespace(repo=str(repo), base="main", head=None, worktree=True, out=str(out), pr=None, replace=False))
        return repo, out, json.loads((out / "hunks.json").read_text()), text

    def index(self, data):
        by_id, by_file = {h["id"]: h for h in data["hunks"]}, {}
        for h in data["hunks"]:
            by_file.setdefault(h["file"], []).append(h["id"])
        return by_id, by_file

    def test_the_new_file_is_rebuilt_from_the_base_and_the_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out, data, text = self.collect(tmp)
            by_id, by_file = self.index(data)
            self.assertEqual(sorted(data["meta"]["file_keys"]), ["app.py", "new.py"])
            (repo / "app.py").unlink(); (repo / "new.py").unlink()          # the disk is not consulted
            got = wb.context_text("head", "app.py", data["meta"], by_id, by_file, {})
            self.assertEqual(got.rstrip("\n"), text.rstrip("\n"))
            self.assertEqual(wb.context_text("head", "new.py", data["meta"], by_id, by_file, {}).rstrip("\n"), "one\ntwo")
            [x] = wb.slice_context("app.py:L22-23@head", data["meta"], {}, by_id, by_file)
            self.assertEqual(x["patch"], " line 21\n line 22")

    def test_an_edit_after_collect_never_shows_as_unchanged_context(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out, data, text = self.collect(tmp)
            by_id, by_file = self.index(data)
            (repo / "caller.py").write_text("def caller():\n    return LATER_EDIT()\n")   # untouched when collected
            (repo / "app.py").write_text(text.replace("line 10\n", "LATER EDIT\n"))       # a changed file, edited again
            [caller] = wb.slice_context("caller.py:L2@head", data["meta"], {}, by_id, by_file)
            self.assertEqual(caller["patch"], " return save()")
            [app] = wb.slice_context("app.py:L10@head", data["meta"], {}, by_id, by_file)
            self.assertEqual(app["patch"], " line 10")
            spec = spec_fixture()
            spec["architecture"]["after"]["links"] = {}
            spec["chapters"][0].update(hunks=["app.py", "new.py"])
            spec["chapters"][0]["diagram"].update(links={}, code={"Check the guard": ["app.py:L3", "caller.py:L1-2@head", "app.py:L10@head"]})
            (out / "spec.json").write_text(json.dumps(spec))
            with contextlib.redirect_stdout(io.StringIO()):
                wb.cmd_render(argparse.Namespace(out=str(out), check=False, shot=False, no_open=True, browser=None))
            page = (out / "index.html").read_text()
            self.assertIn("return save()", page)
            self.assertNotIn("LATER", page)

    def test_context_outside_the_snapshot_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out, data, _ = self.collect(tmp)
            by_id, by_file = self.index(data)
            (Path(tmp) / "secret.txt").write_text("not in the repository\n")
            (repo / "ignored.log").write_text("never collected\n")
            (repo / ".git" / "info" / "exclude").write_text("ignored.log\n")
            (repo / "link.py").symlink_to(Path(tmp) / "secret.txt")
            for ref in ("../secret.txt:L1@head", str(Path(tmp) / "secret.txt") + ":L1@head", "ignored.log:L1@head", "link.py:L1@head"):
                with self.subTest(ref=ref), self.assertRaises(wb.RefError):
                    wb.slice_context(ref, data["meta"], {}, by_id, by_file)

    def test_a_patch_that_cannot_be_rebuilt_asks_for_a_new_collect(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo, out, data, _ = self.collect(tmp)
            by_id, by_file = self.index(data)
            del data["meta"]["file_keys"]                 # as collected by an older wb.py
            with self.assertRaises(wb.RefError) as stop:
                wb.slice_context("app.py:L10@head", data["meta"], {}, by_id, by_file)
            self.assertIn("run collect again", str(stop.exception))

    def test_a_committed_page_reads_its_commits_whatever_is_checked_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "r"
            g = git_repo(repo)
            (repo / "app.py").write_text(self.BASE); g("add", "."); g("commit", "-q", "-m", "base")
            g("checkout", "-q", "-b", "feature")
            (repo / "app.py").write_text(self.BASE.replace("line 3\n", "line three\n")); g("add", "."); g("commit", "-q", "-m", "head")
            out = Path(tmp) / "out"
            with contextlib.redirect_stdout(io.StringIO()):
                wb.cmd_collect(argparse.Namespace(repo=str(repo), base="main", head="feature", worktree=False, out=str(out), pr=None, replace=False))
            data = json.loads((out / "hunks.json").read_text())
            g("checkout", "-q", "main"); (repo / "app.py").write_text("something else entirely\n")
            [x] = wb.slice_context("app.py:L10@head", data["meta"], {}, *self.index(data))
            self.assertEqual((x["patch"], x["rev"]), (" line 10", data["meta"]["head_sha"]))
            [old] = wb.slice_context("app.py:L3@base", data["meta"], {}, *self.index(data))
            self.assertEqual((old["patch"], old["rev"]), (" line 3", data["meta"]["merge_base"]))


class ExcerptRevisionTests(unittest.TestCase):
    """Round 3. What a reader does with an excerpt (copy a command, comment on
    a line) stays on the revision the excerpt shows."""

    def restored(self):
        ex = lambda ctx, rev: {"file": "src/it's.js", "lines": "L1290-1293", "new_start": 1290, "context": ctx, "rev": rev,
                               "added": 0, "removed": 0, "of": None, "dedent": 0}
        return {"spec": {"chapters": [], "verdict": {"evidence": []}}, "meta": {"repo": "/work/repo"}, "hunks": {}, "pins": [],
                "excerpts": {"old": ex("base", "a" * 40), "new": ex("head", "b" * 40), "wt": ex("head", ""),
                             "diff": dict(ex(None, ""), of="src/it's.js#1", added=2)}}

    def test_a_context_excerpt_copies_a_command_for_its_own_revision(self):
        names = ["shellQuote", "editorCommand", "showCommand", "pinClass", "pinBadge", "excerptCard"]
        cards = node_eval(names, "Object.fromEntries(Object.keys(X).map(x => [x, excerptCard(x)]))", self.restored())
        quoted = "'src/it'\\''s.js'"
        old = html.unescape(re.search(r'data-copy="([^"]*)"', cards["old"]).group(1))
        self.assertEqual(old, f"git -C '/work/repo' show aaaaaaaaaaaa:{quoted} | sed -n '1290,1293p'")
        self.assertIn(">git show</button>", cards["old"])
        self.assertIn("show bbbbbbbbbbbb:", html.unescape(cards["new"]))
        for live in ("wt", "diff"):                        # uncommitted context and the change itself: the working file
            self.assertIn("nvim +1290 -- ", html.unescape(cards[live]))
            self.assertIn(">nvim</button>", cards[live])

    def test_a_comment_on_old_code_stays_on_the_old_file(self):
        card = "x => ({ classList: { contains: c => c === 'xc' }, dataset: { x } })"
        sides = node_eval(["rvSideOf"], f"(card => [rvSideOf(card('old'), true), rvSideOf(card('new'), true), rvSideOf(card('diff'), true), "
                          f"rvSideOf(card('diff'), false), rvSideOf(card('old'))])({card})", self.restored())
        self.assertEqual(sides, ["old", "new", "new", "old", "old"])
        template = (HERE / "template.html").read_text()
        self.assertIn('const side = rvSideOf(card, news.length > 0), nums = side === "new" ? news : info.map(i => i.o).filter(Boolean);', template)
        self.assertIn('if (only && (c.side || "new") !== only) continue;', template)


class RankAndRouteTests(unittest.TestCase):
    """Round 3. The first screen shows the most severe pins without bending
    any severity to fit, and a stop on the route is what the author wrote."""

    def pin(self, **change):
        return {"node": "Old entry point", "kind": "blocker", "label": "Second blocker", "text": "Another thing is wrong.",
                "do": "Fix the second thing", **change}

    def test_three_blockers_keep_their_severity_and_two_show(self):
        spec = spec_fixture()
        spec["verdict"]["call"] = "changes needed"
        spec["architecture"]["after"]["pins"][0].update(kind="blocker", level=None)
        spec["architecture"]["after"]["pins"].append(self.pin(top=True))
        spec["chapters"][0]["diagram"]["pins"][0].update(kind="blocker", level=None, label="Third blocker", do="Fix the third thing")
        self.assertEqual(wb.spec_errors(spec), [])
        restored, _, _ = render_spec(spec)
        self.assertEqual([p["kind"] for p in restored["pins"]], ["blocker"] * 3)
        self.assertEqual([p["top"] for p in restored["pins"]], [True, True, False])
        self.assertEqual(node_eval(["plural", "hiddenPins"], "hiddenPins()", restored), "+1 blocker")

    def test_nothing_more_severe_than_the_weakest_top_pin_stays_hidden(self):
        spec = spec_fixture()                             # top: a blocker and a low risk; hidden: a high risk
        spec["verdict"]["call"] = "changes needed"
        spec["architecture"]["after"]["pins"][0].update(kind="blocker", level=None)
        spec["architecture"]["after"]["pins"].append(self.pin(top=True, kind="risk", level="low", label="A small thing"))
        spec["chapters"][0]["diagram"]["pins"][0].update(level="high")
        [error] = [e for e in wb.spec_errors(spec) if "more severe" in e]
        self.assertIn("pin 'Refused callers retry at once' is more severe than top pin 'A small thing'", error)

    def test_a_top_pin_sits_on_the_picture_the_first_screen_draws(self):
        spec = spec_fixture()
        after = spec["architecture"]["after"]
        spec["architecture"]["before"] = {"mermaid": 'flowchart LR\n  A["Old entry point"]', "pins": after.pop("pins")}
        after["links"] = {}
        self.assertTrue(any("architecture.before: top pin 'Unsigned callers break' must sit on architecture.after" in e
                            for e in wb.spec_errors(spec)))

    def test_two_real_steps_with_similar_words_are_two_stops(self):
        spec = spec_fixture()
        spec["architecture"]["after"]["pins"][0].update(do="Verify replies in staging", when="after merge")
        spec["chapters"][0]["diagram"]["pins"][0].update(do="Verify replies in production", when="after merge")
        self.assertEqual(wb.spec_errors(spec), [])
        restored, _, said = render_spec(spec)
        self.assertEqual(len(restored["route"]), 2)
        self.assertIn("actions: pin 'Refused callers retry at once' (\"Verify replies in production\") reads like", said)

    def test_an_identical_action_is_refused_even_behind_a_similar_one(self):
        """Round 4. Linux, Windows, Windows: the third reads like the first and is the second."""
        spec = spec_fixture()
        pins = spec["chapters"][0]["diagram"]["pins"]
        spec["architecture"]["after"]["pins"][0].update(do="Check migration on Linux", when="after merge")
        pins[0].update(do="Check migration on Windows", when="after merge")
        self.assertEqual(wb.spec_errors(spec), [], "two platforms are two stops")
        pins.append({"node": "Request", "kind": "risk", "level": "low", "label": "Third", "text": "A small doubt.",
                     "do": "Check migration on Windows", "when": "after merge"})
        errors = wb.spec_errors(spec)
        self.assertEqual(len([e for e in errors if "repeats the action of pin" in e]), 1, errors)
        self.assertIn("pin 'Third' repeats the action of pin 'Refused callers retry at once'", "\n".join(errors))
        pins[-1].pop("when")                      # the same words before merging are another stop
        self.assertEqual(wb.spec_errors(spec), [])

    def test_rollout_steps_keep_the_order_they_were_written_in(self):
        spec = spec_fixture()
        pins = spec["chapters"][0]["diagram"]["pins"]
        pins[0].update(do="Drain the queue first", when="after merge", level="low")
        pins.append({"node": "Request", "kind": "risk", "level": "high", "label": "Old workers crash", "text": "They read the new format.",
                     "do": "Restart the workers", "when": "after merge"})
        pins.append({"node": "Request", "kind": "risk", "level": "low", "label": "Check one thing", "text": "A small doubt.", "do": "Read the log"})
        spec["architecture"]["after"]["pins"][0].update(level="high")
        self.assertEqual(wb.spec_errors(spec), [])
        restored, _, _ = render_spec(spec)
        by_n = {p["n"]: p["do"] for p in restored["pins"]}
        # Checks before merging by severity; then the rollout as written, the low-risk prerequisite before the high-risk step.
        self.assertEqual([by_n[n] for n in restored["route"]],
                         ["Sign scripts before deploying", "Read the log", "Drain the queue first", "Restart the workers"])

    def test_a_tick_belongs_to_the_action_it_settled(self):
        pin = {"where": "guard", "label": "Unsigned callers break", "do": "Sign scripts before deploying", "when": "before merge"}
        keys = node_eval(["pinKey", "settleKey"], "[" + ", ".join(
            f"settleKey({json.dumps(dict(pin, **c))})" for c in ({}, {"n": 9}, {"do": "sign  scripts before `deploying`."},
                                                                {"do": "Rotate the signing key"}, {"when": "after merge"})) + "]")
        self.assertEqual(keys[0], keys[1])                # renumbering keeps the tick
        self.assertEqual(keys[0], keys[2])                # so do case, spacing and markup
        self.assertNotEqual(keys[0], keys[3])             # another task under the same label is not settled
        self.assertNotEqual(keys[0], keys[4])

    def test_a_long_hidden_note_warns_and_a_very_long_one_is_refused(self):
        spec = spec_fixture()
        spec["chapters"][0]["diagram"]["notes"]["Check the guard"] = " ".join(["word"] * 51)
        self.assertEqual(wb.spec_errors(spec), [])
        _, _, said = render_spec(spec)
        self.assertIn("words: chapter 'guard' note 'Check the guard' has 51 words (aim for 50; over 75 is refused)", said)
        spec["chapters"][0]["diagram"]["notes"]["Check the guard"] = " ".join(["word"] * 76)
        self.assertTrue(any("has 76 words (max 75)" in e for e in wb.spec_errors(spec)))

    def test_the_verdict_may_repeat_a_condition_its_reader_needs(self):
        spec = spec_fixture()
        spec["verdict"]["because"] = "Scripts that never signed requests now get refused, and no test covers them."
        self.assertEqual(wb.spec_errors(spec), [])
        self.assertTrue(any("repeat: verdict.because restates architecture.after pin 1 text" in w for w in wb.spec_warnings(spec)))
        spec["chapters"][0]["caption"] = "Scripts that never signed requests now get refused at the door."
        self.assertTrue(any(e.startswith("repeat: chapter 'guard' caption") for e in wb.spec_errors(spec)))  # elsewhere, still once

    def test_many_checks_that_did_not_pass_cannot_crowd_the_first_screen(self):
        spec = spec_fixture()
        spec["verdict"]["evidence"] += [{"command": f"make suite-{i}", "status": "skipped", "label": f"suite number {i}",
                                         "result": "Not run."} for i in range(9)]
        spec["verdict"]["evidence"].append({"command": "make e2e", "status": "failed", "label": "browser tests", "result": "2 of 9 fail."})
        self.assertEqual(wb.spec_errors(spec), [])
        self.assertEqual(wb.word_count(spec)["30s"], wb.word_count(spec_fixture())["30s"] + 2 + 3)   # two names, not ten
        restored, _, _ = render_spec(spec)
        tally = node_eval(["EV_GROUPS", "evGroup", "evRead", "evidencePick", "evidenceTally"], "evidenceTally()", restored)
        self.assertIn('data-evpop="failed">failed: browser tests</button><button class="ev ev-skipped" data-evpop="skipped">skipped: suite number 0</button>'
                      '<button class="ev ev-skipped" data-evpop="skipped">+8 skipped</button>', tally)
        self.assertEqual(sum(1 for e in restored["spec"]["verdict"]["evidence"] if e["status"] != "passed"), 10)  # every row is still there

    def test_a_reading_is_found_as_read_in_search(self):
        template = (HERE / "template.html").read_text()
        self.assertIn('sub: `${evRead(e) ? "read" : e.status} · ${plain(e.result)}`', template)
        self.assertNotIn("sub: `${e.status} ·", template)


class ProofLinkTests(unittest.TestCase):
    """Round 3. A pin can name the key spot that proves or limits it; the spot
    shows the pin's number as a way back. No new pin, stop or count."""

    def spec(self):
        spec = spotted_spec()
        spec["architecture"]["after"]["pins"][0]["see"] = "guard/request"
        return spec

    def test_a_pin_links_to_its_proof_and_the_spot_links_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            restored, _, said = render_spec(self.spec(), sliced_data(tmp))
        top = restored["pins"][0]
        self.assertEqual(top["see"], {"dock": "ch-guard", "node": "Request", "chapter": "Every request meets the guard"})
        spots = restored["spec"]["chapters"][0]["diagram"]["spots"]
        self.assertEqual({s["node"]: s.get("refs", []) for s in spots}, {"Check the guard": [], "Request": [1]})
        self.assertEqual((len(restored["pins"]), len(restored["route"])), (2, 1))
        self.assertIn("2 pins (1 top)", said)
        page = page_html(restored)
        self.assertIn('<a class="see" href="#" data-see="1" data-tier="deep" title="Every request meets the guard">proof: Request ↗</a>', page)
        chip = page[page.index('<ol class="chips">'):]
        chip = chip[:chip.index("</ol>")]
        self.assertRegex(chip, r'<span class="pin-n ref pc-medium" data-pin="1" data-tier="deep" title="Bears on pin 1: Unsigned callers break">1</span>Request')
        pane = page[page.index('this spot is its proof') - 400:page.index('this spot is its proof') + 500]
        self.assertIn('data-settle="1"', pane)            # the same tick as on the route
        self.assertNotIn("Scripts that never signed", pane)  # the finding is not written a second time
        template = (HERE / "template.html").read_text()   # the hollow number is handled before the row's own click
        self.assertLess(template.index('t.closest(".pin-n.ref[data-pin]")'), template.index('t.closest("[data-spot]")'))

    def test_a_table_that_shows_a_hollow_number_explains_it_in_its_legend(self):
        spec = spec_fixture()
        spec["chapters"][0]["hunks"] = ["app.py"]
        spec["architecture"]["after"]["links"] = {}
        spec["architecture"]["after"]["pins"][0]["see"] = "guard/Signed"
        spec["chapters"][0]["diagram"] = {"table": {"columns": ["Caller", "Before", "Now"], "rows": [
            {"label": "Signed", "cells": ["Passes", "Passes"]}, {"label": "Unsigned", "cells": ["Passes", "Refused"], "status": "changed"}]},
            "code": {"Signed": ["app.py:L12-13"]}}
        with tempfile.TemporaryDirectory() as tmp:
            restored, _, _ = render_spec(spec, sliced_data(tmp))
        page = page_html(restored)
        chapter = page[page.index('id="ch-guard"'):]
        self.assertIn('<i class="pin-n ref pc-medium"></i>proof for a pin elsewhere</span>', chapter)
        self.assertNotIn("proof for a pin elsewhere", page[:page.index('id="ch-guard"')])

    def test_a_target_that_is_not_a_key_spot_is_refused_with_the_choices(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = self.spec()
            spec["architecture"]["after"]["pins"][0]["see"] = "guard/Nowhere"
            said = render_errors(spec, sliced_data(tmp))
            self.assertIn("see 'guard/Nowhere' is not a key spot of chapter 'guard' (nodes with code there: ", said)
            self.assertIn("'Request'", said)
            spec["architecture"]["after"]["pins"][0]["see"] = "nope/Request"
            self.assertIn("no chapter has the id 'nope' (ids: 'guard')", render_errors(spec, sliced_data(tmp)))
            spec["architecture"]["after"]["pins"][0]["see"] = "Request"
            self.assertTrue(any("see names the key spot" in e for e in wb.spec_errors(spec)))


class PageAddressTests(unittest.TestCase):
    """Round 3. Flags in the address are whole keys, and `u` follows the
    browser's history."""

    def test_a_flag_is_a_key_never_part_of_a_file_name(self):
        flags = node_eval(["hashFlags"], '["#hunk=src%2Fexpand.ts%231", "#expand", "#ch-x&zoom=2&shot", "#hunk=zoom%3D1.md%231", ""].map(hashFlags)')
        self.assertEqual(flags[0], {"hunk": "src%2Fexpand.ts%231"})
        self.assertNotIn("expand", flags[0])
        self.assertEqual(flags[1], {"expand": ""})
        self.assertEqual(flags[2], {"ch-x": "", "zoom": "2", "shot": ""})
        self.assertNotIn("zoom", flags[3])
        self.assertEqual(flags[4], {})
        template = (HERE / "template.html").read_text()
        self.assertNotIn('location.hash.includes("expand")', template)
        self.assertNotIn("location.hash.match(/zoom=", template)

    def test_a_changed_first_word_does_not_slide_over_its_sign(self):
        template = (HERE / "template.html").read_text()
        self.assertIn(".xc .d2h-code-line-ctn * { text-indent: 0; }", template)

    def test_every_pushed_address_can_be_left_with_u(self):
        template = (HERE / "template.html").read_text()
        self.assertIn("if (backStack.length <= d) { pushBack(); leaving = null; }", template)
        self.assertIn("const want = refillBack(st.d);", template)

    def test_back_and_forward_end_however_long_the_review(self):
        """Round 4. The page remembers 30 places and the browser any number: restoring
        an entry deeper than 30 must not try to hold more than the page can."""
        stubs = ("const backStack = [], sections = [], plain = s => s; let pushes = 0, zoom = 2; const scrollY = 0;"
                 "const currentIndex = () => 0, updatePill = () => { if (++pushes > 1000) throw new Error('never ends'); };")
        script = stubs + template_parts("BACK_LIMIT", "pushBack", "refillBack") + """
            const out = [];
            for (const depth of [0, 3, 30, 31, 34, 500, undefined]) {
              backStack.length = 0; pushes = 0;
              const want = refillBack(depth);
              out.push([want, backStack.length, pushes]);
            }
            backStack.length = 0; for (let i = 0; i < 40; i++) pushBack();   // 40 jumps
            pushes = 0; const want = refillBack(39);                         // then Back
            out.push([want, backStack.length, pushes]);
            console.log(JSON.stringify(out));"""
        got = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
        self.assertEqual(got[:7], [[0, 0, 0], [3, 3, 3], [30, 30, 30], [30, 30, 30], [30, 30, 30], [30, 30, 30], [0, 0, 0]])
        self.assertEqual(got[7], [30, 30, 0], "a full cache is left alone")
        template = (HERE / "template.html").read_text()
        self.assertNotIn("while (backStack.length <", template)
        self.assertNotIn("backStack.length > 30", template)


class ChapterShotTests(unittest.TestCase):
    """Round 3. While the check fails, --shot takes the three page shots and
    reports the errors; the per-chapter shots wait for a passing check."""

    def run_check(self, errors):
        status = {"errors": errors, "diagrams": 2, "labels": [{"px": 13}], "height": 800, "pictures": []}
        calls = []
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(wb, "page_status", return_value=status), \
                mock.patch.object(wb.subprocess, "run", side_effect=lambda cmd, **k: calls.append(cmd)):
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                failed = wb.check_page(Path(tmp), True, "chromium", ["one", "two"])
        return failed, sum(1 for c in calls if any("screenshot-ch-" in a for a in c)), sum(1 for c in calls if any("--screenshot=" in a for a in c)), said.getvalue()

    def test_chapter_shots_wait_for_a_passing_check(self):
        failed, chapter_shots, shots, said = self.run_check(["label \"x\" is 10.2 px (min 12)"])
        self.assertEqual((failed, chapter_shots, shots), (True, 0, 3))
        self.assertIn("chapter shots wait until the check passes", said)
        self.assertIn("10.2 px (min 12)", said)
        failed, chapter_shots, shots, said = self.run_check([])
        self.assertEqual((failed, chapter_shots, shots), (False, 2, 5))
        self.assertIn("one per chapter (2)", said)


if __name__ == "__main__":
    unittest.main()
