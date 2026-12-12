"""Focused whiteboard regressions; run by make check (Python + Node)."""

import argparse
import contextlib
import html.parser
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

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
const hunkChapter = {}, hid = s => s;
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
                                             "text": "Scripts that never signed requests now get refused."}]}},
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
            wb.cmd_render(argparse.Namespace(out=tmp, check=False, shot=False, no_open=True))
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
        self.assertRegex(stdout, r"words: 30s \d+ \(max 75\) · deep \+\d+")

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
            (lambda s: s["chapters"][0]["diagram"]["notes"].__setitem__("Check the guard", long(51)), "note"),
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
                spec["verdict"]["evidence"][0]["status"] = status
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
        pin = {"node": "Old entry point", "kind": "risk", "level": "medium", "top": True,
               "label": "Old callers stay unguarded", "text": "Anything that bypasses the old entry point skips the guard."}
        return {**pin, **change}

    def test_top_pins_are_one_or_two_on_the_architecture(self):
        spec = spec_fixture()
        spec["architecture"]["after"]["pins"].append(self.top_pin())
        self.assertEqual(wb.spec_errors(spec), [])
        spec["architecture"]["after"]["pins"].append(self.top_pin(label="A third top pin", text="Too many."))
        self.assertTrue(any("at most 2" in e for e in wb.spec_errors(spec)))
        spec = spec_fixture()
        spec["chapters"][0]["diagram"]["pins"][0]["top"] = True
        self.assertTrue(any("architecture picture" in e for e in wb.spec_errors(spec)))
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
                self.assertEqual(any("outranks every top pin" in e for e in errors), outranks, errors)

    def test_the_30_second_view_has_a_hard_word_limit(self):
        spec = spec_fixture()
        spec["tagline"] = " ".join(f"t{i}" for i in range(25))
        spec["architecture"]["after"]["pins"][0].update(label=" ".join(f"a{i}" for i in range(8)),
                                                        text=" ".join(f"b{i}" for i in range(20)))
        self.assertEqual(wb.spec_errors(spec), [])  # 53 words
        spec["architecture"]["after"]["pins"].append(self.top_pin(
            label=" ".join(f"c{i}" for i in range(8)), text=" ".join(f"d{i}" for i in range(20))))
        errors = wb.spec_errors(spec)
        self.assertIn("budget: the 30-second view has 81 words (max 75); shorten the tagline or the top pins", errors)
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
        self.assertEqual(counts["30s"], 10 + 3 + 8)  # tagline and the top pin
        self.assertEqual(counts["notes"], 3)
        self.assertGreater(counts["deep"], 0)

    def test_page_keys_and_shots_cover_both_levels(self):
        template = (HERE / "template.html").read_text()
        for snippet in ('if (k === "z")', 'else if (k === "1") setZoom("glance")', 'else if (k === "2") setZoom("deep")',
                        "<kbd>z</kbd> or <kbd>1</kbd> <kbd>2</kbd>", 'prefs.get("zoom") === "deep" ? "deep" : "glance"'):
            self.assertIn(snippet, template)
        self.assertNotIn("3 min", template)
        self.assertEqual([(name, zoom) for name, zoom, _ in wb.SHOTS],
                         [("screenshot.png", 1), ("screenshot-deep.png", 2)])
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
        spec["bulk"] = [{"label": "Copied file", "text": "Identical to its source.", "hunks": ["file"]}]
        restored, _, stdout = render_spec(spec)
        self.assertEqual(restored["unexplained"], [])
        self.assertIn("(1 as bulk)", stdout)
        spec["bulk"][0]["role"] = "copied"
        self.assertTrue(wb.spec_errors(spec))

    def test_unknown_references_fail_everywhere(self):
        mutations = [
            lambda s: s["chapters"][0]["diagram"]["pins"][0].__setitem__("hunks", ["missing#1"]),
            lambda s: s["architecture"]["after"]["links"].__setitem__("New guard", "missing#1"),
            lambda s: s.__setitem__("bulk", [{"label": "x", "text": "y", "hunks": ["missing"]}]),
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
            "src/app.py": "logic", "bin/link.sh": "logic", "Makefile": "logic",
            "tests/test_link.py": "tests", "pkg/foo_test.go": "tests", "web/a.spec.ts": "tests",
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
        spec["bulk"] = [{"label": "Vendored library", "text": "Copied unchanged.", "hunks": ["vendored/x/lib.js"]}]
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
const totalA = 0, totalR = 0, color = i => 'red';
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
const md = esc, mdInline = esc, tx = esc, plain = s => String(s ?? ''), RISK = r => r;
const hunkCard = id => `<div class="hunk">${id}</div>`;
const main = {};
const $ = () => main, $$ = () => [], linkInline = () => {};
"""


def page_html(restored):
    """The page's main column, rendered by the template's own functions in node."""
    functions = template_parts(
        "renderMain", "verdictStrip", "archBlock", "zoomNext", "mapBlock", "pinIndex", "evidenceBlock", "diagramCard",
        "pinList", "codeBlock", "VERDICT_CLASS", "PIN_ORDER", "pinClass", "pinKind", "tierAttr", "pinBadge",
        "STATUS_LEGEND", "diagramN", "diagrams", "chapterBoard", "allHunks", "dockBlock", "excerptCard",
        "docks", "shellQuote", "editorCommand", "askBtn", "rvBtn")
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
        order = ["ready to merge", "<header>Before", "<header>After", 'class="zoom-next" data-only="glance"',
                 '<div id="deep" data-tier="deep">', 'id="ch-guard"', 'id="risks"', 'id="decisions"', 'id="evidence"']
        positions = [html.lower().index(marker.lower()) for marker in order]
        self.assertEqual(positions, sorted(positions))
        # Each pin's text is written once, under its diagram; indexes link to it.
        visible = re.sub(r'title="[^"]*"', "", html)
        for pin in (spec["architecture"]["after"]["pins"][0], spec["chapters"][0]["diagram"]["pins"][0]):
            self.assertEqual(visible.count(pin["text"]), 1)
            self.assertEqual(visible.count(pin["label"]), 2)  # pin list and Main risks index
        self.assertEqual(visible.count(spec["tagline"]), 1)
        self.assertIn('class="pin-n pc-medium" data-pin="1" title', html)  # top pin: shown at 30 s
        self.assertIn('class="pin-n pc-low" data-pin="2" data-tier="deep"', html)
        self.assertIn('<li class="pc-medium" data-hunk', html)
        self.assertIn('<li class="pc-low" data-tier="deep"', html)
        self.assertIn('<p class="why" data-tier="deep">' + spec["verdict"]["because"], html)
        self.assertIn("+1 more in Deep", html)
        self.assertIn("External integration behavior was not exercised.", html)
        # No chapter dumps its hunks: one quiet link keeps them reachable.
        self.assertIn('<details class="code all"><summary>All 1 hunk in this chapter', html)
        self.assertNotIn('<details class="code all" open', html)
        self.assertNotIn('class="card dock"', html)  # no node names code, so no dock

    def test_chapter_puts_its_key_spots_in_a_drawer_under_chips(self):
        with tempfile.TemporaryDirectory() as tmp:
            restored, _, _ = render_spec(spotted_spec(), sliced_data(tmp))
        html = page_html(restored)
        chapter = html[html.index('id="ch-guard"'):html.index('id="risks"')]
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
        # The pane names the pin by number and label; its text stays said once, under the diagram.
        pin = spotted_spec()["chapters"][0]["diagram"]["pins"][0]
        self.assertEqual(chapter.count(pin["text"]), 1)
        pane = chapter[chapter.index('data-pane="0"'):chapter.index('data-pane="1"')]
        self.assertIn(f'<b>{pin["label"]}</b><span class="k">low risk</span></div>', pane)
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


if __name__ == "__main__":
    unittest.main()
