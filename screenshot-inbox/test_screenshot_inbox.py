"""Tests for screenshot_inbox.py: naming, image headers, git detection, the
store, feedback batches, the command line and the HTTP API."""

import base64
import http.client
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshot_inbox as si  # noqa: E402

SCRIPT = Path(__file__).resolve().parent / "screenshot_inbox.py"
WEB = Path(__file__).resolve().parent / "web"


def png(w=4, h=3):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    raw = b"".join(b"\x00" + b"\x80\x40\x20" * w for _ in range(h))
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def jpeg(w, h):
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


def webp_vp8x(w, h):
    body = b"VP8X" + struct.pack("<I", 10) + b"\x00\x00\x00\x00" + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WEBP" + body


class NamingTest(unittest.TestCase):
    def test_labels_run_a_to_z_then_aa(self):
        cases = {0: "A", 1: "B", 25: "Z", 26: "AA", 27: "AB", 51: "AZ", 52: "BA", 701: "ZZ", 702: "AAA"}
        for n, label in cases.items():
            self.assertEqual(si.label_for(n), label)
            self.assertEqual(si.label_index(label), n)

    def test_slug_and_path_parts_are_safe(self):
        self.assertEqual(si.slugify("Settings page — new Billing!"), "settings-page-new-billing")
        self.assertEqual(si.slugify("!!!"), "screenshot")
        self.assertLessEqual(len(si.slugify("x" * 200)), 48)
        self.assertEqual(si.path_part("feat/login"), "feat-login")
        self.assertEqual(si.path_part("../.."), "_")
        self.assertEqual(si.path_part(""), "_")

    def test_durations(self):
        self.assertEqual(si.parse_duration("90s"), 90)
        self.assertEqual(si.parse_duration("15m"), 900)
        self.assertEqual(si.parse_duration("7d"), 7 * 86400)
        with self.assertRaises(si.UserError):
            si.parse_duration("7")


class ImageTest(unittest.TestCase):
    def test_sniff_and_size(self):
        self.assertEqual(si.sniff(png(5, 7)), "png")
        self.assertEqual(si.image_size(png(5, 7), "png"), (5, 7))
        self.assertEqual(si.sniff(jpeg(1440, 900)), "jpg")
        self.assertEqual(si.image_size(jpeg(1440, 900), "jpg"), (1440, 900))
        gif = b"GIF89a" + struct.pack("<HH", 320, 200) + b"\x00" * 8
        self.assertEqual(si.sniff(gif), "gif")
        self.assertEqual(si.image_size(gif, "gif"), (320, 200))
        self.assertEqual(si.sniff(webp_vp8x(2880, 1800)), "webp")
        self.assertEqual(si.image_size(webp_vp8x(2880, 1800), "webp"), (2880, 1800))

    def test_non_images_and_truncated_headers(self):
        self.assertIsNone(si.sniff(b"<svg></svg>"))
        self.assertIsNone(si.sniff(b""))
        self.assertEqual(si.image_size(b"\x89PNG\r\n\x1a\n", "png"), (0, 0))
        self.assertEqual(si.image_size(b"\xff\xd8\xff", "jpg"), (0, 0))


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class GitTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()

    def test_main_checkout_and_worktree(self):
        repo = self.tmp / "dotfiles"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x")
        wt = self.tmp / "dotfiles__worktrees" / "plannotator-claude"
        git(repo, "worktree", "add", "-q", "-b", "feat/plannotator", str(wt))

        self.assertEqual(si.git_context(repo), {"project": "dotfiles", "worktree": "main", "branch": "main"})
        (wt / "sub").mkdir()
        self.assertEqual(
            si.git_context(wt / "sub"),
            {"project": "dotfiles", "worktree": "plannotator-claude", "branch": "feat/plannotator"},
        )

    def test_unborn_branch_and_outside_git(self):
        repo = self.tmp / "fresh"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "trunk")
        self.assertEqual(si.git_context(repo)["branch"], "trunk")
        plain = self.tmp / "plain"
        plain.mkdir()
        self.assertEqual(si.git_context(plain), {})


class StoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = si.Store(Path(tmp.name))

    def fields(self, **kw):
        base = {"kind": "mock", "title": "Login page", "project": "app", "worktree": "wt", "branch": "b"}
        return {**base, **kw}

    def test_inbox_labels_continue_after_delete_and_restart_after_clear(self):
        a, b, c = (self.store.add_inbox(png(), note) for note in ("first", "", ""))
        self.assertEqual([a["label"], b["label"], c["label"]], ["A", "B", "C"])
        self.assertEqual((self.store.inbox / "A.png").read_bytes(), png())
        self.assertTrue(self.store.delete(b["id"]))
        self.assertEqual(self.store.add_inbox(png())["label"], "D")

        self.assertEqual(self.store.clear_inbox(), 3)
        self.assertEqual(self.store.snapshot()[0]["inbox"], [])
        archived = list(self.store.archive.glob("*/A.png"))
        self.assertEqual(len(archived), 1)
        self.assertEqual(self.store.add_inbox(png())["label"], "A")

    def test_snapshot_is_newest_first_and_etag_tracks_changes(self):
        first = self.store.add_agent([("a.png", png(), "png")], self.fields(title="One"))
        data, etag = self.store.snapshot()
        self.assertEqual(self.store.snapshot()[1], etag)
        meta_path = self.store.agent / "app" / "wt" / Path(first[0]["file"]).with_suffix(".json")
        meta = json.loads(meta_path.read_text())
        meta["created_at"] = "2020-01-01T00:00:00.000Z"
        si.write_json(meta_path, meta)
        self.store.add_agent([("b.png", png(), "png")], self.fields(title="Two"))
        data, etag2 = self.store.snapshot()
        self.assertNotEqual(etag, etag2)
        self.assertEqual([i["title"] for i in data["agent"]], ["Two", "One"])

    def test_group_push_keeps_order_and_unique_names(self):
        items = self.store.add_agent(
            [("before.png", png(), "png"), ("after.png", png(), "png")], self.fields(kind="live")
        )
        self.assertEqual([i["group_index"] for i in items], [0, 1])
        self.assertEqual(items[0]["group"], items[1]["group"])
        self.assertTrue(items[0]["file"].endswith("-live-login-page-1.png"))
        again = self.store.add_agent([("x.png", png(), "png")], self.fields())
        same_second = self.store.add_agent([("x.png", png(), "png")], self.fields())
        self.assertNotEqual(again[0]["file"], same_second[0]["file"])

    def test_broken_or_orphaned_metadata_is_skipped(self):
        self.store.add_agent([("a.png", png(), "png")], self.fields())
        folder = self.store.agent / "app" / "wt"
        (folder / "junk.json").write_text("{not json")
        si.write_json(folder / "orphan.json", {"id": "0123456789ab", "file": "missing.png", "created_at": si.now_iso()})
        self.assertEqual(len(self.store.snapshot()[0]["agent"]), 1)

    def test_prune_removes_old_agent_screenshots_only(self):
        old = self.store.add_agent([("a.png", png(), "png")], self.fields(title="Old"))[0]
        self.store.add_agent([("b.png", png(), "png")], self.fields(title="New"))
        self.store.add_inbox(png())
        meta_path = Path(old["path"]).with_suffix(".json")
        meta = json.loads(meta_path.read_text())
        meta["created_at"] = "2020-01-01T00:00:00.000Z"
        si.write_json(meta_path, meta)

        gone, _ = self.store.prune(86400, dry_run=True)
        self.assertEqual([i["title"] for i in gone], ["Old"])
        self.assertTrue(Path(old["path"]).exists())

        self.store.prune(86400)
        data = self.store.snapshot()[0]
        self.assertEqual([i["title"] for i in data["agent"]], ["New"])
        self.assertEqual(len(data["inbox"]), 1)


def batch(**kw):
    """A feedback batch as annotate.js sends it."""
    base = {
        "url": "http://localhost:5173/settings/billing",
        "title": "Billing",
        "viewport": {"width": 1440, "height": 900},
        "scroll": {"x": 0, "y": 320},
        "dpr": 2,
        "user_agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "context": {"root": "/home/me/app", "project": "app", "worktree": "feat-plans", "branch": "feat/plans", "toplevel": "/home/me/app"},
        "capture": {"method": "display-media"},
        "note": "",
        "pins": [
            {
                "n": 1, "note": "Less padding here", "tag": "h3", "text": "Pro",
                "selector": 'div[data-testid="plan-Pro"] > h3',
                "html": "<h3>Pro</h3>",
                "rect": {"x": 332, "y": 120.5, "width": 220, "height": 24},
                "point": {"x": 400, "y": 130},
                "styles": {"padding": "16px 24px", "font": "700 18px/24px Inter"},
                "source": {"file": "src/components/PlanCard.tsx", "line": 42, "column": 7, "via": "data-src", "target": "element", "of": "<h3>"},
                "components": ["PlanCard", "PlanList", "App"],
            },
            {
                "n": 2, "note": "Primary button", "tag": "span", "selector": ".lib-btn > span",
                "source": {"file": "src/Fancy.tsx", "line": 8, "via": "react-debugSource", "target": "component", "of": "<LibButton>"},
                "also": [{"file": "src/Fancy.tsx", "line": 8, "column": 10, "via": "data-src", "target": "ancestor", "of": "<section>"}],
            },
        ],
        "shapes": [
            {"type": "box", "x": 320, "y": 110, "width": 250, "height": 50, "pin": 1, "relation": "encloses"},
            {"type": "arrow", "x1": 700, "y1": 400, "x2": 560, "y2": 330, "pin": None,
             "target": {"tag": "p", "selector": "#footnote", "source": {"file": "src/App.tsx", "line": 13, "column": 9}}},
        ],
    }
    return {**base, **kw}


def data_url(data):
    return "data:image/png;base64," + base64.b64encode(data).decode()


class FeedbackStoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = si.Store(Path(tmp.name))

    def test_labels_continue_after_delete_and_restart_after_clear(self):
        f1 = self.store.add_feedback(batch(screenshot=data_url(png(8, 6))), "http://localhost:5173")
        f2 = self.store.add_feedback(batch(), "http://127.0.0.1:3000")
        self.assertEqual([f1["label"], f2["label"]], ["F1", "F2"])
        self.assertEqual((f1["origin"], f1["port"], f1["width"]), ("http://localhost:5173", 5173, 8))
        self.assertEqual((self.store.feedback / "F1" / "screenshot.png").read_bytes(), png(8, 6))
        self.assertEqual(f2["file"], "")
        self.assertIsNone(f2["src"])
        self.assertTrue(self.store.delete(f2["id"]))
        self.assertFalse((self.store.feedback / "F2").exists())
        self.assertEqual(self.store.add_feedback(batch())["label"], "F3")

        self.assertEqual(self.store.clear_feedback(), 2)
        self.assertEqual(self.store.snapshot()[0]["feedback"], [])
        self.assertEqual(len(list(self.store.archive.glob("*/feedback/F1/batch.json"))), 1)
        self.assertEqual(self.store.add_feedback(batch())["label"], "F1")

    def test_origin_falls_back_to_the_page_url(self):
        item = self.store.add_feedback(batch(), "https://evil.example")
        self.assertEqual((item["origin"], item["port"]), ("http://localhost:5173", 5173))

    def test_rejects_empty_batches_and_bad_screenshots(self):
        with self.assertRaises(si.UserError):
            self.store.add_feedback(batch(pins=[], shapes=[]))
        with self.assertRaises(si.UserError):
            self.store.add_feedback(batch(screenshot="data:image/png;base64," + base64.b64encode(b"<svg/>").decode()))
        with self.assertRaises(si.UserError):
            self.store.add_feedback(["not", "a", "batch"])
        self.assertFalse(self.store.feedback.exists() and any(self.store.feedback.iterdir()))

    def test_browser_json_is_bounded(self):
        big = batch(note="x" * 50000, pins=[{"n": 1, "note": "n", "deep": [[[[[[[[[["too deep"]]]]]]]]]]}])
        self.store.add_feedback(big)
        meta, _ = self.store.read_feedback(self.store.feedback / "F1")
        self.assertEqual(len(meta["note"]), si.MAX_FIELD)
        self.assertNotIn("too deep", json.dumps(meta["pins"][0]))
        self.assertEqual(si.clamp({"a": float("inf"), "b": [1] * 3000}), {"a": None, "b": [1] * 2000})

    def test_snapshot_summary_and_pin_status(self):
        self.store.add_feedback(batch())
        folder = self.store.feedback / "F1"
        entry = self.store.set_pin(folder, 2, "question", "  Filled blue?  ")
        self.assertEqual((entry["status"], entry["reply"]), ("question", "Filled blue?"))
        self.store.set_pin(folder, 2, None, "Filled blue, like Save?")
        item = self.store.snapshot()[0]["feedback"][0]
        self.assertEqual([p["status"] for p in item["pins"]], ["open", "question"])
        self.assertEqual(item["pins"][1]["reply"], "Filled blue, like Save?")
        self.assertEqual(item["pins"][0]["source"], "src/components/PlanCard.tsx:42:7")
        self.assertEqual((item["project"], item["worktree"], item["shapes"]), ("app", "feat-plans", 2))
        self.assertNotIn("html", json.dumps(item))
        with self.assertRaises(si.UserError) as e:
            self.store.set_pin(folder, 7, "done", None)
        self.assertIn("pins: 1, 2", str(e.exception))

    def test_resolving_a_batch(self):
        self.store.add_feedback(batch())
        self.store.add_feedback(batch())
        f = self.store.feedback
        self.assertEqual(self.store.feedback_folder("F1"), f / "F1")
        self.assertEqual(self.store.feedback_folder("feedback f2"), f / "F2")
        self.assertEqual(self.store.feedback_folder("2"), f / "F2")
        self.assertEqual(self.store.feedback_folder("latest"), f / "F2")
        self.assertEqual(self.store.feedback_folder(str(f / "F1" / "batch.json")), f / "F1")
        with self.assertRaises(si.UserError) as e:
            self.store.feedback_folder("F9")
        self.assertIn("current: F1, F2", str(e.exception))

    def test_latest_prefers_the_checkout_you_are_in(self):
        here = Path("/home/me/app").resolve()
        self.store.add_feedback(batch())
        self.store.add_feedback(batch(context={"root": "/home/me/other", "toplevel": "/home/me/other"}))
        f = self.store.feedback
        self.assertEqual(self.store.feedback_folder("latest"), f / "F2")
        self.assertEqual(self.store.feedback_folder("latest", here), f / "F1")
        self.assertEqual(self.store.feedback_folder("F2", here), f / "F2")
        self.assertEqual(self.store.feedback_folder("latest", Path("/elsewhere")), f / "F2")

    def test_same_checkout(self):
        here = Path("/home/me/app").resolve()
        self.assertIs(si.same_checkout({"toplevel": "/home/me/app", "root": "/home/me/app/web"}, here), True)
        self.assertIs(si.same_checkout({"toplevel": "/home/me/app-wt"}, here), False)
        # A Vite root outside git: the same when one holds the other.
        self.assertIs(si.same_checkout({"root": "/home/me/app/web"}, here), True)
        self.assertIs(si.same_checkout({"root": "/home/me"}, here), True)
        self.assertIs(si.same_checkout({"root": "/home/me/other"}, here), False)
        self.assertIsNone(si.same_checkout({}, here))

    def test_markdown_has_what_an_agent_needs(self):
        self.store.add_feedback(batch(screenshot=data_url(png()), note="Tighten the whole card"))
        folder = self.store.feedback / "F1"
        self.store.set_pin(folder, 1, "done", "Padding is 12px now")
        meta, status = self.store.read_feedback(folder)
        md = si.feedback_markdown(folder, meta, status, {"toplevel": "/somewhere/else"})
        for line in (
            "# Feedback F1",
            "- Page: http://localhost:5173/settings/billing (“Billing”)",
            "- Project: app › feat-plans, branch feat/plans; Vite root `/home/me/app`",
            "- Heads up: this came from the app served from `/home/me/app`, but you are in `/somewhere/else`. "
            "The source paths below are files in `/home/me/app`: edit them there",
            "- Viewport: 1440×900 CSS px at 2x, scrolled to (0, 320)",
            f"- Screenshot: {folder / 'screenshot.png'} (4×3 px, a real capture of the browser tab",
            "> Tighten the whole card",
            "## Pin 1 · done",
            "> Less padding here",
            "- Your reply: Padding is 12px now",
            "- Source: `src/components/PlanCard.tsx:42:7` (the `<h3>` itself, from data-src)",
            "- Components: PlanCard ‹ PlanList ‹ App",
            '- Element: `<h3>` “Pro”, selector `div[data-testid="plan-Pro"] > h3`',
            "- Box: 220×24 at (332, 120.5) in page CSS px",
            "- Styles: padding 16px 24px; font 700 18px/24px Inter",
            "- Drawn: a box 250×50 at (320, 110), around it",
            "  <h3>Pro</h3>",
            "## Pin 2 · open",
            "- Source: `src/Fancy.tsx:8` (where `<LibButton>` is used, from React debug info)",
            "- Also: `src/Fancy.tsx:8:10` (its nearest stamped ancestor `<section>`, from data-src)",
            "## Drawings without a pin",
            "- an arrow from (700, 400) to (560, 330), over `<p>`, selector `#footnote`, source `src/App.tsx:13:9`",
            "screenshot-inbox feedback F1 --pin N --status done",
        ):
            self.assertIn(line, md)
        self.assertEqual(si.browser_name(batch()["user_agent"]), "Chrome 131 on macOS")
        md = si.feedback_markdown(folder, meta, status, {"toplevel": "/home/me/app"})
        self.assertNotIn("Heads up", md)


class CliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.data = self.tmp / "data"
        self.work = self.tmp / "myrepo"
        self.work.mkdir()
        git(self.work, "init", "-q", "-b", "main")
        (self.work / "shot.png").write_bytes(png(8, 6))
        (self.work / "notes.txt").write_text("hello")

    def run_cli(self, *args):
        env = {**os.environ, "SCREENSHOT_INBOX_DIR": str(self.data), "SCREENSHOT_INBOX_PORT": "9"}
        env.pop("CLAUDECODE", None)
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args], cwd=self.work, env=env, capture_output=True, text=True
        )

    def test_push_stores_image_and_metadata(self):
        r = self.run_cli(
            "push", "shot.png", "--kind", "live", "--title", "Dashboard after fix",
            "--desc", "Chart axis no longer clipped.", "--url", "http://localhost:3000",
            "--tags", "charts, fix", "--ref", "screenshot c", "--agent", "pi",
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Pushed 1 live screenshot · myrepo › main", r.stdout)
        self.assertIn("http://localhost:9/#a/", r.stdout)
        metas = list((self.data / "agent" / "myrepo" / "main").glob("*.json"))
        self.assertEqual(len(metas), 1)
        meta = json.loads(metas[0].read_text())
        self.assertEqual(meta["kind"], "live")
        self.assertEqual(meta["tags"], ["charts", "fix"])
        self.assertEqual(meta["ref"], "C")
        self.assertEqual(meta["agent"], "pi")
        self.assertEqual((meta["width"], meta["height"]), (8, 6))
        self.assertEqual(meta["cwd"], str(self.work))
        self.assertTrue(metas[0].name.endswith("-live-dashboard-after-fix.json"))

    def test_push_requires_kind_and_title_and_real_images(self):
        r = self.run_cli("push", "shot.png", "--title", "x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--kind", r.stderr)
        r = self.run_cli("push", "shot.png", "notes.txt", "--kind", "mock", "--title", "x")
        self.assertEqual(r.returncode, 1)
        self.assertIn("notes.txt: not a PNG", r.stderr)
        self.assertFalse((self.data / "agent").exists(), "nothing is written when one image is bad")
        r = self.run_cli("push", "shot.png", "--kind", "mock", "--title", "x" * 61)
        self.assertEqual(r.returncode, 1)
        self.assertIn("60 or fewer", r.stderr)
        r = self.run_cli("push", "shot.png", "--kind", "mock", "--title", "x" * 60)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_path_and_list_resolve_inbox_labels(self):
        store = si.Store(si.ensure_root(self.data))
        store.add_inbox(png(), "the broken header")
        store.add_inbox(png())
        r = self.run_cli("path", "a", "screenshot B")
        self.assertEqual(r.stdout.split(), [str(self.data / "inbox" / "A.png"), str(self.data / "inbox" / "B.png")])
        r = self.run_cli("path", "latest")
        self.assertEqual(r.stdout.strip(), str(self.data / "inbox" / "B.png"))
        r = self.run_cli("path", "Q")
        self.assertEqual(r.returncode, 1)
        self.assertIn("current: A, B", r.stderr)
        r = self.run_cli("list", "--inbox")
        self.assertIn("“the broken header”", r.stdout)
        self.assertTrue(r.stdout.startswith("B "))

    def test_feedback_list_print_and_update(self):
        self.assertIn("No feedback yet.", self.run_cli("feedback", "list").stdout)
        r = self.run_cli("feedback")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no feedback latest (current: none yet)", r.stderr)
        store = si.Store(si.ensure_root(self.data))
        store.add_feedback(batch(), "http://localhost:5173")
        r = self.run_cli("feedback", "list")
        self.assertRegex(r.stdout, r"^F1 +just now +2 pins, 2 open +localhost:5173/settings/billing  \(app › feat-plans\)")
        r = self.run_cli("feedback", "F1", "--pin", "1", "--status", "done", "--reply", "Done: 12px")
        self.assertEqual((r.returncode, r.stdout), (0, "F1 pin 1: done — Done: 12px\n"), r.stderr)
        r = self.run_cli("feedback", "latest")
        self.assertIn("## Pin 1 · done", r.stdout)
        self.assertIn("- Your reply: Done: 12px", r.stdout)
        self.assertIn("1 open", self.run_cli("feedback", "list").stdout)
        r = self.run_cli("feedback", "F1", "--json")
        self.assertEqual(json.loads(r.stdout)["status"]["pins"]["1"]["status"], "done")
        r = self.run_cli("feedback", "F1", "--status", "done")
        self.assertEqual(r.returncode, 1)
        self.assertIn("need --pin", r.stderr)
        r = self.run_cli("feedback", "F1", "--pin", "1", "--status", "wontfix")
        self.assertEqual(r.returncode, 2)

    def test_feedback_from_this_checkout_and_others(self):
        store = si.Store(si.ensure_root(self.data))
        mine = {"root": str(self.work), "project": "myrepo", "worktree": "main", "branch": "main", "toplevel": str(self.work)}
        store.add_feedback(batch(context=mine))
        store.add_feedback(batch())
        r = self.run_cli("feedback", "list")
        self.assertRegex(r.stdout, r"(?m)^F2 .*\(app › feat-plans\)$")
        self.assertRegex(r.stdout, r"(?m)^F1 .*\(myrepo › main, this checkout\)$")
        r = self.run_cli("feedback", "list", "--here")
        self.assertEqual([l.split()[0] for l in r.stdout.splitlines()], ["F1"])
        self.assertTrue(json.loads(self.run_cli("feedback", "list", "--json").stdout)[1]["here"])
        # latest is F1, the newest from here, though F2 is newer.
        r = self.run_cli("feedback", "latest")
        self.assertIn("# Feedback F1", r.stdout)
        self.assertEqual(r.stderr, "")
        self.assertNotIn("Heads up", r.stdout)
        r = self.run_cli("feedback", "F2")
        self.assertIn("- Heads up: this came from the app served from `/home/me/app`", r.stdout)
        r = self.run_cli("feedback", "F2", "--here")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--here only goes with `feedback list`", r.stderr)

        shutil.rmtree(store.feedback / "F1")
        r = self.run_cli("feedback", "latest")
        self.assertIn("# Feedback F2", r.stdout)
        self.assertIn(f"note: no feedback from this checkout ({self.work}); F2 is the newest from anywhere, from app › feat-plans", r.stderr)
        r = self.run_cli("feedback", "list", "--here")
        self.assertIn(f"No feedback from this checkout ({self.work}); `feedback list` shows all 1.", r.stdout)

    def test_list_and_prune_on_an_empty_directory(self):
        self.assertIn("The inbox is empty.", self.run_cli("list", "--inbox").stdout)
        self.assertIn("No agent screenshots.", self.run_cli("list").stdout)
        r = self.run_cli("prune", "--older-than", "7d")
        self.assertEqual(r.returncode, 0, r.stderr)


class ServerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = si.Store(Path(tmp.name))
        self.server = si.Server(("127.0.0.1", 0), si.make_handler(self.store, "127.0.0.1", 0))
        self.port = self.server.server_address[1]
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None, write=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"X-Screenshot-Inbox": "1"} if write else {}
        conn.request(method, path, body=body, headers={**h, **(headers or {})})
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r, data

    def test_page_embeds_the_current_items(self):
        self.store.add_inbox(png())
        r, body = self.request("GET", "/")
        self.assertEqual(r.status, 200)
        self.assertIn(b'"label":"A"', body)
        self.assertIn(b'data-tab="feedback"', body)
        self.assertNotIn(b"__BOOT__*/;", body.split(b"window.__SI__ = ")[1][:20])

    def test_paste_list_poll_and_fetch(self):
        r, body = self.request("POST", "/api/inbox", png(10, 4), {"Content-Type": "image/png", "X-Note": "hi%20there"})
        self.assertEqual(r.status, 201)
        item = json.loads(body)
        self.assertEqual((item["label"], item["note"], item["width"]), ("A", "hi there", 10))

        r, body = self.request("GET", "/api/items", write=False)
        etag = r.getheader("ETag")
        self.assertEqual(json.loads(body)["inbox"][0]["id"], item["id"])
        r, body = self.request("GET", "/api/items", headers={"If-None-Match": etag}, write=False)
        self.assertEqual((r.status, body), (304, b""))

        r, body = self.request("GET", item["src"], write=False)
        self.assertEqual(body, png(10, 4))
        self.assertIn("immutable", r.getheader("Cache-Control"))
        self.assertEqual(r.getheader("Content-Type"), "image/png")

    def test_thumbnail_note_delete_and_clear(self):
        _, body = self.request("POST", "/api/inbox", png(), {"Content-Type": "image/png"})
        item = json.loads(body)
        r, _ = self.request("POST", f"/api/thumb/{item['id']}", png(2, 2))
        self.assertEqual(r.status, 200)
        r, body = self.request("GET", f"/t/{item['id']}", write=False)
        self.assertEqual(body, png(2, 2))
        r, _ = self.request("POST", f"/api/item/{item['id']}/note", json.dumps({"note": "look at the header"}))
        self.assertEqual(r.status, 200)
        self.assertEqual(self.store.snapshot()[0]["inbox"][0]["note"], "look at the header")

        r, _ = self.request("DELETE", f"/api/item/{item['id']}")
        self.assertEqual(r.status, 200)
        r, _ = self.request("DELETE", f"/api/item/{item['id']}")
        self.assertEqual(r.status, 404)

        self.request("POST", "/api/inbox", png(), {"Content-Type": "image/png"})
        r, body = self.request("POST", "/api/inbox/clear")
        self.assertEqual(json.loads(body)["cleared"], 1)
        _, body = self.request("POST", "/api/inbox", png(), {"Content-Type": "image/png"})
        self.assertEqual(json.loads(body)["label"], "A")

    def test_feedback_from_an_app_on_another_localhost_port(self):
        origin = {"Origin": "http://localhost:5173"}
        r, _ = self.request("OPTIONS", "/api/feedback", headers={
            **origin, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-screenshot-inbox",
            "Access-Control-Request-Private-Network": "true",
        }, write=False)
        self.assertEqual(r.status, 204)
        self.assertEqual(r.getheader("Access-Control-Allow-Origin"), "http://localhost:5173")
        self.assertIn("X-Screenshot-Inbox", r.getheader("Access-Control-Allow-Headers"))
        self.assertEqual(r.getheader("Access-Control-Allow-Private-Network"), "true")

        body = json.dumps(batch(screenshot=data_url(png(6, 4))))
        r, data = self.request("POST", "/api/feedback", body, {**origin, "Content-Type": "application/json"})
        self.assertEqual(r.status, 201, data)
        self.assertEqual(r.getheader("Access-Control-Allow-Origin"), "http://localhost:5173")
        item = json.loads(data)
        self.assertEqual((item["label"], item["port"], item["width"]), ("F1", 5173, 6))
        self.assertEqual(item["prompt"], f"Use the screenshot-inbox skill and address feedback F1 ({self.store.feedback / 'F1'})")
        r, data = self.request("GET", item["src"], write=False)
        self.assertEqual(data, png(6, 4))

        self.store.set_pin(self.store.feedback / "F1", 1, "done", "fixed")
        r, data = self.request("GET", "/api/feedback/status", headers=origin, write=False)
        self.assertEqual(r.getheader("Access-Control-Allow-Origin"), "http://localhost:5173")
        pins = json.loads(data)["batches"][0]["pins"]
        self.assertEqual((pins[0]["status"], pins[0]["reply"]), ("done", "fixed"))
        r, data = self.request("GET", "/api/feedback/status", headers={"Origin": "http://localhost:3000"}, write=False)
        self.assertEqual(json.loads(data)["batches"], [])

        r, data = self.request("GET", "/api/items", write=False)
        self.assertEqual(json.loads(data)["feedback"][0]["label"], "F1")
        r, _ = self.request("POST", f"/api/thumb/{item['id']}", png(2, 2))
        self.assertEqual(r.status, 200)
        r, data = self.request("POST", "/api/feedback/clear")
        self.assertEqual(json.loads(data)["cleared"], 1)

    def test_feedback_status_matches_the_app_by_its_vite_root(self):
        # Two apps on one port at different times share an origin. The
        # absolute Vite root tells them apart, even when their worktree names
        # collide; a batch without context falls back to the origin.
        origin = {"Origin": "http://localhost:5173"}
        other = {"root": "/tmp/app19", "project": "app19", "worktree": "feat-plans", "branch": "feat/plans", "toplevel": "/tmp/app19"}
        for b in (batch(), batch(context=other), batch(context=None)):
            r, data = self.request("POST", "/api/feedback", json.dumps(b), {**origin, "Content-Type": "application/json"})
            self.assertEqual(r.status, 201, data)

        def status(query):
            _, data = self.request("GET", "/api/feedback/status" + query, headers=origin, write=False)
            return [b["label"] for b in json.loads(data)["batches"]]

        self.assertEqual(status("?root=%2Fhome%2Fme%2Fapp"), ["F3", "F1"])
        self.assertEqual(status("?root=%2Ftmp%2Fapp19"), ["F3", "F2"])
        self.assertEqual(status(""), ["F3", "F2", "F1"])

    def test_feedback_is_closed_to_other_sites(self):
        evil = {"Origin": "https://evil.example"}
        r, _ = self.request("OPTIONS", "/api/feedback", headers={**evil, "Access-Control-Request-Method": "POST"}, write=False)
        self.assertEqual(r.status, 403)
        self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))
        # Other write paths never grant CORS, even to localhost.
        r, _ = self.request("OPTIONS", "/api/inbox", headers={"Origin": "http://localhost:5173"}, write=False)
        self.assertEqual(r.status, 403)
        r, _ = self.request("POST", "/api/feedback", json.dumps(batch()), {"Origin": "http://localhost:5173"}, write=False)
        self.assertEqual(r.status, 403)
        r, data = self.request("POST", "/api/feedback", b"{not json", {"Content-Type": "application/json"})
        self.assertEqual(r.status, 400)
        r, data = self.request("POST", "/api/feedback", json.dumps(batch(pins=[], shapes=[])))
        self.assertEqual(r.status, 400)
        self.assertIn(b"nothing to send", data)

    def test_serves_the_overlay_script(self):
        r, data = self.request("GET", "/annotate.js", write=False)
        self.assertEqual(r.status, 200)
        self.assertTrue(r.getheader("Content-Type").startswith("text/javascript"))
        self.assertIn(b"__inboxAnnotate", data)
        r, data = self.request("GET", "/annotate.js", headers={"If-None-Match": r.getheader("ETag")}, write=False)
        self.assertEqual((r.status, data), (304, b""))

    def test_serves_only_the_pages_css_and_js(self):
        for name, ctype in (("inbox.css", "text/css"), ("inbox.js", "text/javascript"), ("plan.css", "text/css"), ("plan.js", "text/javascript")):
            r, data = self.request("GET", f"/web/{name}", write=False)
            self.assertEqual(r.status, 200, name)
            self.assertTrue(r.getheader("Content-Type").startswith(ctype), name)
            self.assertEqual(r.getheader("Cache-Control"), "no-cache")
            self.assertEqual(data, (WEB / name).read_bytes())
            r, data = self.request("GET", f"/web/{name}", headers={"If-None-Match": r.getheader("ETag")}, write=False)
            self.assertEqual((r.status, data), (304, b""))
        for name in ("inbox.html", "nope.js", "../screenshot_inbox.py", "%2e%2e/screenshot_inbox.py", "", "inbox.js/x"):
            r, _ = self.request("GET", f"/web/{name}", write=False)
            self.assertEqual(r.status, 404, name)

    def test_edited_page_files_show_without_a_restart(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        web = Path(tmp.name) / "web"
        shutil.copytree(WEB, web)
        with unittest.mock.patch.object(si, "WEB", web):
            r, first = self.request("GET", "/web/inbox.css", write=False)
            etag = r.getheader("ETag")
            (web / "inbox.css").write_text("body{color:red}\n")
            (web / "inbox.html").write_text((WEB / "inbox.html").read_text().replace("<title>Screenshot Inbox", "<title>Edited"))
            r, data = self.request("GET", "/web/inbox.css", headers={"If-None-Match": etag}, write=False)
            self.assertEqual((r.status, data), (200, b"body{color:red}\n"))
            r, body = self.request("GET", "/")
            self.assertIn(b"<title>Edited</title>", body)
            # A missing file stops the viewer when it starts, naming the file.
            (web / "plan.js").unlink()
            with self.assertRaisesRegex(si.UserError, "plan.js is missing"):
                si.check_pages()
        si.check_pages()

    def test_rejects_cross_site_writes_bad_hosts_traversal_and_non_images(self):
        r, _ = self.request("POST", "/api/inbox", png(), {"Content-Type": "image/png"}, write=False)
        self.assertEqual(r.status, 403)
        r, _ = self.request("GET", "/api/items", headers={"Host": "evil.example:7777"}, write=False)
        self.assertEqual(r.status, 403)
        r, _ = self.request("GET", "/api/items", headers={"Host": "localhost:9999"}, write=False)
        self.assertEqual(r.status, 200)
        r, _ = self.request("GET", "/f/../../../etc/passwd", write=False)
        self.assertEqual(r.status, 404)
        r, _ = self.request("GET", "/f/%2e%2e/%2e%2e/etc/hosts", write=False)
        self.assertEqual(r.status, 404)
        r, body = self.request("POST", "/api/inbox", b"<svg/>", {"Content-Type": "image/svg+xml"})
        self.assertEqual(r.status, 400)
        self.assertIn(b"not a PNG", body)
        r, _ = self.request("POST", "/api/thumb/0123456789ab", png())
        self.assertEqual(r.status, 404)


class DeliverTest(unittest.TestCase):
    """Handing a batch to the agent in its checkout through workmux."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve() / "wt"
        (self.top / "demo-app").mkdir(parents=True)
        which = unittest.mock.patch.object(si.shutil, "which", return_value="/usr/bin/workmux")
        which.start()
        self.addCleanup(which.stop)
        self.calls = []

    def fake(self, entries, send_rc=0, stderr=""):
        def run(cmd, cwd, **kw):
            self.calls.append((cmd, cwd))
            if cmd[1] == "list":
                return subprocess.CompletedProcess(cmd, 0, json.dumps(entries), "")
            return subprocess.CompletedProcess(cmd, send_rc, "", stderr)
        return run

    def item(self, **kw):
        return {"label": "F3", "path": "/data/feedback/F3", "toplevel": str(self.top), "root": str(self.top / "demo-app"), **kw}

    def test_sends_the_prompt_to_the_one_agent_in_the_checkout(self):
        entries = [
            {"handle": "repo", "path": str(self.top.parent), "agent_statuses": ["done"]},
            {"handle": "wt", "path": str(self.top), "agent_statuses": ["working"]},
        ]
        d = si.deliver_feedback(self.item(), self.fake(entries))
        self.assertEqual(d, {"sent": True, "worktree": "wt"})
        cmd, cwd = self.calls[-1]
        self.assertEqual(cmd[:3], ["workmux", "send", "wt"])
        self.assertIn("address feedback F3", cmd[3])
        self.assertEqual(cwd, str(self.top))

    def test_an_app_outside_git_finds_its_worktree_by_the_vite_root(self):
        entries = [{"handle": "wt", "path": str(self.top), "agent_statuses": ["done"]}]
        d = si.deliver_feedback(self.item(toplevel=""), self.fake(entries))
        self.assertEqual(d, {"sent": True, "worktree": "wt"})

    def test_does_not_guess_the_checkout(self):
        for item, entries, reason in [
            (self.item(toplevel="", root=""), [], "does not say which checkout"),
            (self.item(), [], "workmux has no worktree"),
        ]:
            d = si.deliver_feedback(item, self.fake(entries))
            self.assertFalse(d["sent"])
            self.assertIn(reason, d["reason"])
        self.assertFalse(any(c[0][1] == "send" for c in self.calls))

    def test_an_agent_whose_status_was_cleared_still_gets_it(self):
        # `workmux list` shows "-" (no statuses) for an agent you looked at.
        entries = [{"handle": "wt", "path": str(self.top), "agent_statuses": []}]
        self.assertEqual(si.deliver_feedback(self.item(), self.fake(entries)), {"sent": True, "worktree": "wt"})

    def test_says_why_workmux_did_not_send(self):
        entries = [{"handle": "wt", "path": str(self.top), "agent_statuses": ["waiting"]}]
        for rc, stderr, reason in [
            (3, "Error: agent_waiting: ...", "the agent in wt is waiting on a dialog"),
            (4, "Error: ambiguous_target: ...", "several agents run in wt, so it is not clear which one to hand it to"),
            (5, "Error: agent_not_found: ...", "no agent is running in wt"),
            (6, "Error: send_stalled: the agent did not react\n", "send_stalled: the agent did not react"),
        ]:
            d = si.deliver_feedback(self.item(), self.fake(entries, rc, stderr))
            self.assertEqual(d, {"sent": False, "worktree": "wt", "reason": reason})

    def test_the_server_reports_the_delivery_unless_the_overlay_turns_it_off(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = si.Store(Path(tmp.name))
        handed = []
        def deliver(item, prompt=None):
            handed.append((item["label"], prompt))
            return {"sent": True, "worktree": "feat-plans"}
        server = si.Server(("127.0.0.1", 0), si.make_handler(store, "127.0.0.1", 0, deliver))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(path):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
            conn.request("POST", path, json.dumps(batch()), {"X-Screenshot-Inbox": "1", "Content-Type": "application/json"})
            data = json.loads(conn.getresponse().read())
            conn.close()
            return data

        self.assertEqual(post("/api/feedback")["delivery"], {"sent": True, "worktree": "feat-plans"})
        self.assertNotIn("delivery", post("/api/feedback?deliver=0"))
        self.assertEqual(handed, [("F1", None)])

    def test_an_answer_reaches_the_agent_with_its_own_prompt(self):
        item = {"label": "F3", "path": "/data/feedback/F3", "toplevel": str(self.top)}
        entries = [{"handle": "wt", "path": str(self.top), "agent_statuses": ["done"]}]
        si.deliver_feedback(item, self.fake(entries), si.answer_prompt(item, 2))
        self.assertEqual(self.calls[-1][0][3], "Use the screenshot-inbox skill: I answered you on pin 2 of feedback F3 (/data/feedback/F3)")


class AnswerTest(unittest.TestCase):
    """The user answering the agent about a pin, from the overlay."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = si.Store(Path(tmp.name))
        self.item = self.store.add_feedback(batch(), "http://localhost:5173")
        self.folder = Path(self.item["path"])
        self.handed = []
        def deliver(item, prompt=None):
            self.handed.append(prompt)
            return {"sent": False, "reason": "workmux is not installed"}
        self.server = si.Server(("127.0.0.1", 0), si.make_handler(self.store, "127.0.0.1", 0, deliver))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def answer(self, body, origin="http://localhost:5173", query=""):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        conn.request("POST", "/api/feedback/answer" + query, json.dumps(body),
                      {"X-Screenshot-Inbox": "1", "Content-Type": "application/json", "Origin": origin})
        r = conn.getresponse()
        data = json.loads(r.read())
        conn.close()
        return r, data

    def test_the_conversation_reopens_the_pin_and_the_agent_sees_it(self):
        self.store.set_pin(self.folder, 1, "question", "Primary as in filled blue?")
        r, data = self.answer({"id": self.item["id"], "pin": 1, "text": "Yes, like Save"})
        self.assertEqual(r.status, 200, data)
        self.assertEqual(r.getheader("Access-Control-Allow-Origin"), "http://localhost:5173")
        self.assertEqual(data["prompt"], f"Use the screenshot-inbox skill: I answered you on pin 1 of feedback F1 ({self.folder})")
        self.assertEqual(data["delivery"]["reason"], "workmux is not installed")
        self.assertEqual(self.handed, [data["prompt"]])

        self.store.set_pin(self.folder, 1, "done", "Now filled blue")
        meta, status = self.store.read_feedback(self.folder)
        pin = self.store._feedback_summary(self.folder, meta, status)["pins"][0]
        self.assertEqual([(m["from"], m["text"]) for m in pin["thread"]], [
            ("agent", "Primary as in filled blue?"), ("user", "Yes, like Save"), ("agent", "Now filled blue")])
        self.assertEqual((pin["status"], pin["reply"]), ("done", "Now filled blue"))

        self.answer({"id": self.item["id"], "pin": 1, "text": "Not fixed: still grey on hover"}, query="?deliver=0")
        self.assertEqual(len(self.handed), 1)
        meta, status = self.store.read_feedback(self.folder)
        md = si.feedback_markdown(self.folder, meta, status)
        self.assertIn("## Pin 1 · open", md)
        self.assertIn("  - You: Primary as in filled blue?\n  - User: Yes, like Save\n  - You: Now filled blue\n  - User: Not fixed: still grey on hover", md)
        self.assertIn("The user answered you", md)

    def test_a_reply_written_before_threads_is_kept(self):
        status = {"pins": {"1": {"status": "question", "reply": "Which blue?"}}}
        si.write_json(self.folder / "status.json", status)
        self.store.answer_pin(self.folder, 1, "The brand blue")
        _, status = self.store.read_feedback(self.folder)
        self.assertEqual([m["text"] for m in si.pin_thread(status["pins"]["1"])], ["Which blue?", "The brand blue"])

    def test_refuses_what_it_cannot_place(self):
        r, _ = self.answer({"id": self.item["id"], "pin": 1, "text": "x"}, origin="http://localhost:3000")
        self.assertEqual(r.status, 403)
        r, _ = self.answer({"id": "0" * 12, "pin": 1, "text": "x"})
        self.assertEqual(r.status, 404)
        r, data = self.answer({"id": self.item["id"], "pin": 9, "text": "x"})
        self.assertEqual(r.status, 400)
        r, data = self.answer({"id": self.item["id"], "pin": 1, "text": "  "})
        self.assertIn("empty", data["error"])



def report(root, repo="myrepo", name="feat-x", checkout="/src/myrepo"):
    """A whiteboard report as `wb.py render` leaves it."""
    folder = root / repo / name
    folder.mkdir(parents=True)
    (folder / "index.html").write_text("<!doctype html><title>report</title>")
    si.write_json(folder / "spec.json", {"title": "Feature X", "risk": "low", "tagline": "Adds X.",
                                         "verdict": {"call": "ready to merge", "because": "Tests pass."}})
    si.write_json(folder / "hunks.json", {"meta": {"repo": checkout, "repo_name": repo, "base": "main",
                                                   "head": name, "head_sha": "abc1234def"}, "files": [], "hunks": {}})
    return folder


class WhiteboardTest(unittest.TestCase):
    """Questions on whiteboard reports, asked from the report's page."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.wb = self.tmp / "whiteboard"
        self.folder = report(self.wb)
        self.store = si.Store(self.tmp / "data", self.wb)
        self.handed = []
        def deliver(item, prompt=None):
            self.handed.append((item, prompt))
            return {"sent": True, "worktree": "feat-x"}
        self.server = si.Server(("127.0.0.1", 0), si.make_handler(self.store, "127.0.0.1", 0, deliver))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r, data

    def ask(self, body):
        r, data = self.request("POST", "/api/wb/ask", json.dumps(body),
                               {"X-Screenshot-Inbox": "1", "Content-Type": "application/json"})
        return r, json.loads(data)

    def test_lists_reports_with_their_questions(self):
        (self.wb / "myrepo" / ".hidden").mkdir()
        (self.wb / "myrepo" / ".hidden" / "index.html").write_text("x")
        [item] = self.store.snapshot()[0]["whiteboard"]
        self.assertEqual((item["id"], item["url"], item["title"], item["call"], item["checkout"]),
                         ("myrepo/feat-x", "/wb/myrepo/feat-x/", "Feature X", "ready to merge", "/src/myrepo"))
        self.assertEqual((item["questions"], item["waiting"], item["shot"]), (0, 0, None))
        _, etag = self.store.snapshot()
        si.add_message(self.folder, "user", "Why X?", target="verdict")
        data, etag2 = self.store.snapshot()
        self.assertNotEqual(etag, etag2)
        self.assertEqual((data["whiteboard"][0]["questions"], data["whiteboard"][0]["waiting"]), (1, 1))
        self.assertEqual(si.Store(self.tmp / "data").snapshot()[0]["whiteboard"], [])

    def test_a_conversation_about_a_question(self):
        q = si.add_message(self.folder, "user", "Why X?", target="pin:2", title="Pin 2 · X", context="high risk: X")
        self.assertEqual((q["label"], q["target"], q["waiting"]), ("Q1", "pin:2", True))
        si.add_message(self.folder, "agent", "Because **Y**.", n=1)
        q = si.add_message(self.folder, "user", "And Z?", n=1)
        self.assertEqual([(m["from"], m["text"]) for m in q["thread"]],
                         [("user", "Why X?"), ("agent", "Because **Y**."), ("user", "And Z?")])
        self.assertEqual(si.add_message(self.folder, "user", "Another", target="ch:a")["n"], 2)
        with self.assertRaisesRegex(si.UserError, r"no question Q7 \(questions: Q1, Q2\)"):
            si.add_message(self.folder, "agent", "x", n=7)
        with self.assertRaisesRegex(si.UserError, "only the user"):
            si.add_message(self.folder, "agent", "x")
        with self.assertRaisesRegex(si.UserError, "empty"):
            si.add_message(self.folder, "user", "  ", n=1)
        md = si.questions_markdown(self.folder, si.read_questions(self.folder))
        self.assertIn("## Q1 · Pin 2 · X — waiting for your answer", md)
        self.assertIn("> high risk: X", md)
        self.assertIn("Waiting for your answer: Q1, Q2.", md)

    def test_questions_belong_to_the_commit_the_report_was_made_from(self):
        si.add_message(self.folder, "user", "Why X?", target="pin:2")
        self.assertEqual(json.loads((self.folder / "questions.json").read_text())["version"], "abc1234def")
        # The report is made again, in the same folder, from a new commit.
        meta = json.loads((self.folder / "hunks.json").read_text())
        meta["meta"]["head_sha"] = "fff0000aaa"
        si.write_json(self.folder / "hunks.json", meta)
        self.assertEqual(si.read_questions(self.folder), [])
        self.assertEqual(self.store.snapshot()[0]["whiteboard"][0]["questions"], 0)
        with self.assertRaisesRegex(si.UserError, "no question Q1"):
            si.add_message(self.folder, "agent", "Because Y", n=1)
        q = si.add_message(self.folder, "user", "Still X?", target="pin:2")
        self.assertEqual((q["label"], len(q["thread"])), ("Q1", 1))
        old = json.loads((self.folder / "questions-abc1234def.json").read_text())
        self.assertEqual(old["questions"][0]["thread"][0]["text"], "Why X?")
        # Uncommitted work has no head: its diff tells versions apart.
        meta["meta"]["head_sha"] = None
        si.write_json(self.folder / "hunks.json", meta)
        self.assertTrue(si.report_version(self.folder).startswith("diff-"))
        self.assertEqual(si.read_questions(self.folder), [])

    def test_serves_the_report_and_only_its_page_files(self):
        r, _ = self.request("GET", "/wb/myrepo/feat-x")
        self.assertEqual((r.status, r.getheader("Location")), (301, "/wb/myrepo/feat-x/"))
        r, body = self.request("GET", "/wb/myrepo/feat-x/")
        self.assertEqual((r.status, body), (200, b"<!doctype html><title>report</title>"))
        for path in ("/wb/myrepo/feat-x/hunks.json", "/wb/myrepo/feat-x/questions.json", "/wb/myrepo/nope/",
                     "/wb/..%2F..%2Fdata/feat-x/", "/wb/myrepo/feat-x/a/index.html"):
            self.assertEqual(self.request("GET", path)[0].status, 404, path)

    def test_asking_hands_the_question_to_the_agent_in_the_reports_checkout(self):
        r, data = self.ask({"report": "myrepo/feat-x", "text": "Why X?", "target": "pin:2", "title": "Pin 2 · X"})
        self.assertEqual(r.status, 201, data)
        self.assertEqual(data["prompt"], f"Use the whiteboard skill: answer question Q1 on the report in {self.folder}")
        self.assertEqual(self.handed, [({"toplevel": "/src/myrepo"}, data["prompt"])])
        self.assertEqual(data["delivery"], {"sent": True, "worktree": "feat-x"})
        r, data = self.ask({"report": "myrepo/feat-x", "text": "And Z?", "n": 1})
        self.assertEqual(r.status, 200, data)
        self.assertIn("answer my follow-up on question Q1", data["prompt"])
        r, body = self.request("GET", "/api/wb/questions?report=myrepo/feat-x")
        self.assertEqual([m["text"] for m in json.loads(body)["questions"][0]["thread"]], ["Why X?", "And Z?"])

    def test_asking_refuses_what_it_cannot_place(self):
        self.assertEqual(self.ask({"report": "myrepo/nope", "text": "x"})[0].status, 404)
        self.assertEqual(self.ask({"report": str(self.folder), "text": "x"})[0].status, 404)
        self.assertEqual(self.ask({"report": "myrepo/feat-x", "text": "x", "n": 4})[0].status, 400)
        self.assertEqual(self.ask({"report": "myrepo/feat-x", "text": "x", "n": "1"})[0].status, 400)
        r, _ = self.request("POST", "/api/wb/ask", json.dumps({"report": "myrepo/feat-x", "text": "x"}), {"Content-Type": "application/json"})
        self.assertEqual(r.status, 403)
        r, _ = self.request("OPTIONS", "/api/wb/ask", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"})
        self.assertEqual(r.status, 403)
        self.assertEqual(self.handed, [])

    def test_cli_prints_and_answers_questions(self):
        si.add_message(self.folder, "user", "Why X?", target="verdict", title="The verdict")
        env = {**os.environ, "SCREENSHOT_INBOX_DIR": str(self.tmp / "data"), "WHITEBOARD_DIR": str(self.wb)}
        def cli(*args):
            return subprocess.run([sys.executable, str(SCRIPT), "questions", *args], env=env, capture_output=True, text=True)
        r = cli("list")
        self.assertRegex(r.stdout, r"myrepo/feat-x .* 1 question, 1 waiting +Feature X")
        r = cli(str(self.folder / "index.html"))
        self.assertIn("## Q1 · The verdict — waiting for your answer", r.stdout)
        r = cli("myrepo/feat-x", "--q", "1", "--reply", "Because tests pass.")
        self.assertEqual(r.returncode, 0, r.stderr)
        last = si.read_questions(self.folder)[0]["thread"][-1]
        self.assertEqual((last["from"], last["text"]), ("agent", "Because tests pass."))
        self.assertIn("Every question is answered.", cli("myrepo/feat-x").stdout)
        r = cli("myrepo/feat-x", "--q", "1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--q N and --reply", r.stderr)
        self.assertIn("no whiteboard report at nope", cli("nope").stderr)


class ReviewTest(unittest.TestCase):
    """Reviews of whiteboard reports: comments on lines and pins, sent as one
    batch, and the agent's verdicts on them."""

    request = WhiteboardTest.request

    def setUp(self):
        WhiteboardTest.setUp(self)
        data = json.loads((self.folder / "hunks.json").read_text())
        data["files"] = [{"path": "app/server.py"}, {"path": "app/page.html"}]
        si.write_json(self.folder / "hunks.json", data)

    LINE = {"kind": "change", "target": "lines", "file": "app/server.py", "lines": "L14-15",
            "excerpt": "+    body = read(64 * 1024)\n+    text = body['text']", "text": "Cap text at 4 KB."}
    PIN = {"kind": "concern", "target": "pin:3", "title": "Pin 3 · Hands it to workmux",
           "context": "medium risk: the wrong agent", "text": "Can this reach the wrong agent?"}
    NIT = {"kind": "nit", "target": "lines", "file": "app/page.html", "lines": "L9", "side": "old", "text": "Poll less."}

    def post(self, body):
        r, data = self.request("POST", "/api/wb/review", json.dumps(body),
                               {"X-Screenshot-Inbox": "1", "Content-Type": "application/json"})
        return r, json.loads(data)

    def cli(self, *args):
        env = {**os.environ, "SCREENSHOT_INBOX_DIR": str(self.tmp / "data"), "WHITEBOARD_DIR": str(self.wb)}
        return subprocess.run([sys.executable, str(SCRIPT), "review", *args], env=env, capture_output=True, text=True)

    def test_a_review_is_numbered_and_its_comments_wait_for_a_verdict(self):
        r = si.add_review(self.folder, [self.LINE, self.PIN], "Two things.")
        self.assertEqual((r["label"], r["summary"], r["waiting"]), ("R1", "Two things.", 2))
        c1, c2 = r["comments"]
        self.assertEqual((c1["label"], c1["kind"], c1["file"], c1["lines"], c1["side"], c1["status"]),
                         ("C1", "change", "app/server.py", "L14-15", "new", "open"))
        self.assertEqual((c2["target"], c2["title"], c2["thread"][0]["text"]),
                         ("pin:3", "Pin 3 · Hands it to workmux", "Can this reach the wrong agent?"))
        self.assertEqual(si.add_review(self.folder, [self.NIT])["label"], "R2")
        saved = json.loads((self.folder / "reviews.json").read_text())
        self.assertEqual((saved["version"], [r["n"] for r in saved["reviews"]]), ("abc1234def", [1, 2]))

    def test_comments_must_name_their_kind_and_place(self):
        bad = [
            ([], "at least one comment"),
            ([{**self.LINE, "kind": "praise"}], "kind is one of change, concern, nit"),
            ([{**self.LINE, "text": "  "}], "empty"),
            ([{**self.LINE, "lines": "14-15"}], "L12 or L12-18"),
            ([{**self.LINE, "lines": "L15-14"}], "L12 or L12-18"),
            ([{**self.LINE, "file": "elsewhere.py"}], "not in the report's diff"),
            ([{**self.PIN, "target": "verdict"}], '"lines" or on "pin:N"'),
            ([self.LINE] * (si.MAX_COMMENTS + 1), "at most"),
        ]
        for comments, msg in bad:
            with self.assertRaisesRegex(si.UserError, msg):
                si.add_review(self.folder, comments)
        self.assertFalse((self.folder / "reviews.json").exists())

    def test_every_verdict_comes_before_any_done(self):
        si.add_review(self.folder, [self.LINE, self.PIN, self.NIT])
        with self.assertRaisesRegex(si.UserError, r"give C2, C3 a verdict first"):
            si.review_reply(self.folder, "agent", 1, 1, "Done in abc1234: capped.", "done")
        si.review_reply(self.folder, "agent", 1, 1, "Will cap it at 4 KB.", "will-change")
        si.review_reply(self.folder, "agent", 1, 2, "The checkout is checked first, `app/server.py:L40`.", "not-a-bug")
        c3 = si.review_reply(self.folder, "agent", 1, 3, "Stop polling when nothing waits?", "question")
        self.assertEqual((c3["status"], c3["waiting"]), ("question", False))
        with self.assertRaisesRegex(si.UserError, "names the change"):
            si.review_reply(self.folder, "agent", 1, 1, "Capped it.", "done")
        c1 = si.review_reply(self.folder, "agent", 1, 1, "Done in 3f2a9c1: a longer question gets a 413.", "done")
        self.assertEqual([m["from"] for m in c1["thread"]], ["user", "agent", "agent"])
        self.assertEqual(si.read_reviews(self.folder)[0]["waiting"], 0)
        md = si.review_markdown(self.folder, si.read_reviews(self.folder)[0], [])
        self.assertIn("Waiting for the user's answer on C3", md)
        self.assertNotIn("nothing is left to change", md)
        with self.assertRaisesRegex(si.UserError, "verdict is one of"):
            si.review_reply(self.folder, "agent", 1, 1, "x", "fixed")
        with self.assertRaisesRegex(si.UserError, r"no comment C9 \(comments: C1-C3\)"):
            si.review_reply(self.folder, "agent", 1, 9, "x", "question")
        with self.assertRaisesRegex(si.UserError, r"no review R4 \(reviews: R1\)"):
            si.review_reply(self.folder, "agent", 4, 1, "x", "question")

    def test_a_single_comment_can_be_done_at_once(self):
        si.add_review(self.folder, [self.LINE])
        c = si.review_reply(self.folder, "agent", 1, 1, "Done at app/server.py:L15.", "done")
        self.assertEqual(c["status"], "done")

    def test_reviews_belong_to_the_commit_the_report_was_made_from(self):
        si.add_review(self.folder, [self.LINE])
        meta = json.loads((self.folder / "hunks.json").read_text())
        meta["meta"]["head_sha"] = "fff0000aaa"
        si.write_json(self.folder / "hunks.json", meta)
        self.assertEqual(si.read_reviews(self.folder), [])
        self.assertEqual(si.add_review(self.folder, [self.LINE])["label"], "R1")
        old = json.loads((self.folder / "reviews-abc1234def.json").read_text())
        self.assertEqual(old["reviews"][0]["comments"][0]["thread"][0]["text"], "Cap text at 4 KB.")

    def test_sending_a_review_hands_it_to_the_agent(self):
        r, data = self.post({"report": "myrepo/feat-x", "comments": [self.LINE, self.PIN], "summary": "Two things."})
        self.assertEqual(r.status, 201, data)
        self.assertEqual(data["prompt"], f"Use the whiteboard skill: address review R1 on the report in {self.folder}")
        self.assertEqual(self.handed, [({"toplevel": "/src/myrepo"}, data["prompt"])])
        self.assertEqual(data["delivery"], {"sent": True, "worktree": "feat-x"})
        si.review_reply(self.folder, "agent", 1, 2, "Should it?", "question")
        r, data = self.post({"report": "myrepo/feat-x", "r": 1, "c": 2, "text": "Yes, stop it."})
        self.assertEqual(r.status, 200, data)
        self.assertEqual(data["prompt"], f"Use the whiteboard skill: answer my reply on comment C2 of review R1 on the report in {self.folder}")
        self.assertEqual((data["comment"]["status"], data["comment"]["waiting"], data["review"]["waiting"]), ("question", True, 2))
        r, body = self.request("GET", "/api/wb/reviews?report=myrepo/feat-x")
        [review] = json.loads(body)["reviews"]
        self.assertEqual([m["text"] for m in review["comments"][1]["thread"]], ["Can this reach the wrong agent?", "Should it?", "Yes, stop it."])

    def test_sending_refuses_what_it_cannot_place(self):
        self.assertEqual(self.post({"report": "myrepo/nope", "comments": [self.LINE]})[0].status, 404)
        self.assertEqual(self.post({"report": "myrepo/feat-x", "comments": [{**self.LINE, "kind": "x"}]})[0].status, 400)
        self.assertEqual(self.post({"report": "myrepo/feat-x", "r": 1, "c": 1, "text": "x"})[0].status, 400)
        self.assertEqual(self.post({"report": "myrepo/feat-x", "r": "1", "c": 1, "text": "x"})[0].status, 400)
        self.assertEqual(self.post({"comments": [self.LINE]})[0].status, 400)
        r, _ = self.request("POST", "/api/wb/review", json.dumps({"report": "myrepo/feat-x", "comments": [self.LINE]}),
                            {"Content-Type": "application/json"})
        self.assertEqual(r.status, 403)
        self.assertEqual(self.handed, [])

    def test_cli_prints_a_review_and_records_verdicts(self):
        self.assertIn("No reviews on", self.cli("myrepo/feat-x").stdout)
        si.add_review(self.folder, [self.LINE, {**self.PIN, "text": "Fenced ```code``` inside."}], "Two things.")
        out = self.cli(str(self.folder)).stdout
        self.assertIn("# Review R1 on the whiteboard report: Feature X", out)
        self.assertIn("## C1 · Change · `app/server.py:L14-15` — needs your verdict", out)
        self.assertIn("```diff\n+    body = read(64 * 1024)\n+    text = body['text']\n```", out)
        self.assertIn("## C2 · Concern · `pin:3` Pin 3 · Hands it to workmux — needs your verdict", out)
        self.assertIn("> medium risk: the wrong agent", out)
        self.assertIn("No verdict yet: C1, C2. Give every comment a verdict before you change any code", out)
        r = self.cli("myrepo/feat-x", "R1", "--c", "1", "--status", "will-change", "--reply", "Will cap it.")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "R1 C1: will-change — the user sees it on the report's page"), r.stderr)
        r = self.cli("myrepo/feat-x", "--c", "1", "--status", "done", "--reply", "Done in abc1234.")
        self.assertEqual(r.returncode, 1)
        self.assertIn("give C2 a verdict first", r.stderr)
        self.cli("myrepo/feat-x", "--c", "2", "--status", "not-a-bug", "--reply", "Checked at app/server.py:L40.")
        out = self.cli("myrepo/feat-x").stdout
        self.assertIn("Change the code for C1, and record each", out)
        self.cli("myrepo/feat-x", "--c", "1", "--status", "done", "--reply", "Done in abc1234.")
        self.assertIn("Every comment has a verdict", self.cli("myrepo/feat-x").stdout)
        si.review_reply(self.folder, "user", 1, 2, "Are you sure?")
        self.assertIn("The user replied on C2", self.cli("myrepo/feat-x", "r1").stdout)
        self.assertIn("--c N, --status and --reply", self.cli("myrepo/feat-x", "--c", "1").stderr)
        self.assertIn("no review R5", self.cli("myrepo/feat-x", "R5").stderr)
        self.assertIn("a review is R1", self.cli("myrepo/feat-x", "Q1").stderr)
        data = json.loads(self.cli("myrepo/feat-x", "--json").stdout)
        self.assertEqual([c["status"] for c in data["review"]["comments"]], ["done", "not-a-bug"])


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


class PageScriptTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "node not found")
    def test_page_scripts_parse(self):
        for name in ("inbox.js", "plan.js"):
            r = subprocess.run(["node", "--check", str(WEB / name)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{name}: {r.stderr}")

    def test_each_page_loads_its_files_after_one_boot_marker(self):
        for page, marker in (("inbox", "window.__SI__ = null/*__BOOT__*/;"), ("plan", "window.__PLAN__ = null/*__PLAN__*/;")):
            html = si.read_page(page)
            self.assertEqual(html.count(marker.split(" = ")[1]), 1, page)
            # The script runs after the boot data, so it reads the same global.
            self.assertIn(f'<script>{marker}</script>\n<script src="/web/{page}.js"></script>', html)
            self.assertIn(f'<link rel="stylesheet" href="/web/{page}.css">', html)
            self.assertNotIn("<style>", html)

    def test_each_tab_but_the_inbox_has_the_filter_rows(self):
        html, js = si.read_page("inbox"), (WEB / "inbox.js").read_text()
        for tab in ("agent", "feedback", "whiteboard", "plans"):
            self.assertIn(f"filterBar('{tab}', {{", js)
        # Each has a panel for when the filters hide everything, besides its "none yet" one.
        for panel in ("a-empty", "f-nomatch", "wb-nomatch", "pl-nomatch"):
            self.assertIn(f'id="{panel}" hidden', html)
        # Agent Screenshots keeps the localStorage keys it always used.
        self.assertIn("const pre = tab === 'agent' ? '' : tab + '.'", js)

    def test_tab_key_follows_the_tab_bar(self):
        import re
        order = ["inbox", "agent", "plans", "feedback", "whiteboard"]
        self.assertEqual(re.findall(r'role="tab" data-tab="(\w+)"', si.read_page("inbox")), order)
        self.assertIn("const TABS = " + str(order).replace('"', "'") + ";", (WEB / "inbox.js").read_text())


if __name__ == "__main__":
    unittest.main()
