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
    """Smallest valid diagram-led spec: one chapter covering the fixture hunk."""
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
                                   "links": {"New guard": "file#1"}}},
        "chapters": [{
            "id": "guard", "title": "Every request meets the guard", "risk": "low",
            "caption": "Requests from the old entry point now meet the guard first.",
            "diagram": {
                "mermaid": 'flowchart LR\n  R["Request"] --> G["Check the guard"]',
                "links": {"Check the guard": "file#1"},
                "notes": {"Check the guard": "Refuses unsigned requests."},
                "pins": [{"node": "Check the guard", "kind": "risk", "level": "medium",
                          "label": "Unsigned callers break", "text": "Scripts that never signed requests now get refused."}],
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
        self.assertIn("2 diagrams, 1 pins", stdout)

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
            (lambda s: s.__setitem__("tagline", long(31)), "tagline"),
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
        spec["tagline"] = long(29) + " [here](#hunk:file#1)"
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


class VerdictTests(unittest.TestCase):
    def test_verdict_follows_blocker_pins_and_coverage(self):
        spec = spec_fixture()
        render_spec(spec)
        spec["chapters"][0]["diagram"]["pins"][0].update(kind="blocker")
        rejects(self, spec)  # ready to merge with a blocker
        spec["verdict"]["call"] = "changes needed"
        render_spec(spec)
        spec["chapters"][0]["diagram"]["pins"][0].update(kind="question")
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
    def test_pins_are_numbered_in_page_order_and_inherit_node_links(self):
        spec = spec_fixture()
        spec["architecture"]["after"]["pins"] = [{"node": "New guard", "kind": "decision", "basis": "inferred",
                                                  "label": "Guard, not rewrite", "text": "Keeps the old entry point."}]
        restored, _, _ = render_spec(spec)
        pins = restored["pins"]
        self.assertEqual([p["n"] for p in pins], [1, 2])
        self.assertEqual([p["where"] for p in pins], ["architecture.after", "guard"])
        self.assertEqual(pins[0]["hunks"], ["file#1"])  # from the node's link
        self.assertEqual(restored["spec"]["chapters"][0]["diagram"]["pins"][0]["n"], 2)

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


class PageTests(unittest.TestCase):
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

    def test_layout_puts_pictures_first_and_states_each_pin_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            spec = spec_fixture()
            spec["architecture"]["before"] = {"mermaid": 'flowchart LR\n  A["Old entry point"]'}
            restored, _, _ = render_spec(spec, fixture_data(tmp))
        functions = template_parts(
            "renderMain", "verdictStrip", "archBlock", "mapBlock", "pinIndex", "evidenceBlock", "diagramCard",
            "pinList", "codeBlock", "VERDICT_CLASS", "PIN_ORDER", "pinClass", "pinKind", "pinBadge",
            "STATUS_LEGEND", "diagramN", "diagrams")
        harness = """
const D = JSON.parse(process.argv[1]), S = D.spec, M = D.meta, H = D.hunks;
const chapters = S.chapters, bulk = S.bulk || [], PINS = D.pins;
const totalA = 0, totalR = 0, color = i => 'red';
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
const md = esc, mdInline = esc, tx = esc, plain = s => String(s ?? ''), RISK = r => r;
const hunkCard = id => `<div class="hunk">${id}</div>`;
const main = {};
const $ = () => main, $$ = () => [], linkInline = () => {};
"""
        html = subprocess.run(["node", "-e", harness + functions + "\nrenderMain(); console.log(main.innerHTML);",
                               json.dumps(restored)], capture_output=True, text=True, check=True).stdout
        order = ["ready to merge", "<header>Before", "<header>After", 'id="ch-guard"', 'id="risks"',
                 'id="decisions"', 'id="evidence"']
        positions = [html.lower().index(marker.lower()) for marker in order]
        self.assertEqual(positions, sorted(positions))
        # The pin's text is written once, under its diagram; indexes link to it.
        visible = re.sub(r'title="[^"]*"', "", html)
        self.assertEqual(visible.count(spec["chapters"][0]["diagram"]["pins"][0]["text"]), 1)
        self.assertEqual(visible.count("Unsigned callers break"), 2)  # pin list and Main risks index
        self.assertIn('class="pin-n pc-medium" data-pin="1"', html)
        self.assertIn("External integration behavior was not exercised.", html)
        self.assertIn('<details class="code">', html)  # code stays collapsed
        self.assertNotIn('<details class="code" open', html)


if __name__ == "__main__":
    unittest.main()
