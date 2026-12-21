"""Tests for screenshot_inbox.py: naming, image headers, git detection, the
store, feedback batches, the command line and the HTTP API."""

import base64
import http.client
import json
import re
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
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


class RouteTest(unittest.TestCase):
    """Pins and drawings keep the page (route) they were made on."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = si.Store(Path(tmp.name))

    def test_route_of_matches_the_overlay(self):
        cases = {
            "http://localhost:5173/settings/billing": "/settings/billing",
            "http://localhost:5173/settings/billing?tab=2#plans": "/settings/billing",
            "http://localhost:5173/#/inbox": "/#/inbox",
            "http://localhost:5173/app#!/inbox?x=1": "/app#!/inbox",
            "http://localhost:5173": "/",
            "javascript:alert(1)": "",
            "not a url": "",
            "": "",
        }
        for url, want in cases.items():
            self.assertEqual(si.route_of(url), want, url)

    def test_item_route_prefers_its_own_then_legacy_url_then_the_batch(self):
        page = "http://localhost:5173/#/b"
        self.assertEqual(si.item_route({"route": "/#/a"}, page), "/#/a")
        self.assertEqual(si.item_route({"url": "http://localhost:5173/#/a"}, page), "/#/a")
        self.assertEqual(si.item_route({}, page), "/#/b")
        # Malformed or foreign metadata is not a place to show a reply.
        self.assertEqual(si.item_route({"route": 42, "url": "javascript:x"}, page), "/#/b")
        self.assertEqual(si.item_route({"route": "#/a"}, page), "/#/b")
        self.assertEqual(si.item_route({"url": "http://evil.example/#/a"}, page), "/#/b")
        # A drawing from before routes has none.
        self.assertIsNone(si.item_route({}, page, legacy_url=False))
        self.assertEqual(si.item_route({"route": "/#/a"}, page, legacy_url=False), "/#/a")

    def multi_page(self, **kw):
        pins = batch()["pins"]
        return batch(
            url="http://localhost:5173/#/b",
            pins=[{**pins[0], "route": "/#/a", "url": "http://localhost:5173/#/a"}, {**pins[1], "route": "/#/b"}],
            shapes=[
                {"type": "box", "x": 1, "y": 1, "width": 9, "height": 9, "pin": None, "route": "/#/a"},
                {"type": "box", "x": 2, "y": 2, "width": 9, "height": 9, "pin": None, "route": "/#/b"},
            ],
            **kw,
        )

    def test_summary_and_markdown_keep_each_page(self):
        self.store.add_feedback(self.multi_page())
        item = self.store.snapshot()[0]["feedback"][0]
        self.assertEqual([p["route"] for p in item["pins"]], ["/#/a", "/#/b"])
        folder = self.store.feedback / "F1"
        md = si.feedback_markdown(folder, *self.store.read_feedback(folder))
        self.assertIn("- Pages: pin 1 was made on another page than `/#/b`, where Send was pressed; the screenshot shows only `/#/b`", md)
        self.assertIn("> Less padding here\n\n- Page: `/#/a` (not the page in the screenshot)", md)
        self.assertNotIn("> Primary button\n\n- Page:", md)
        self.assertIn("- a box 9×9 at (1, 1) (on `/#/a`, not the page in the screenshot)", md)
        self.assertIn("- a box 9×9 at (2, 2)\n", md)

    def test_older_batches_read_as_before(self):
        # From before routes: pins without route, the second with a URL of
        # another page, and drawings with no page at all.
        old = batch()
        old["pins"][1]["url"] = "http://localhost:5173/settings/team"
        self.store.add_feedback(old)
        self.store.add_feedback(batch())
        a, b = sorted(self.store.snapshot()[0]["feedback"], key=lambda i: i["n"])
        self.assertEqual([p["route"] for p in a["pins"]], ["/settings/billing", "/settings/team"])
        self.assertEqual([p["route"] for p in b["pins"]], ["/settings/billing", "/settings/billing"])
        md = si.feedback_markdown(self.store.feedback / "F1", *self.store.read_feedback(self.store.feedback / "F1"))
        self.assertIn("- Page: `/settings/team`", md)
        self.assertIn("(the page it was drawn on was not recorded)", md)
        md = si.feedback_markdown(self.store.feedback / "F2", *self.store.read_feedback(self.store.feedback / "F2"))
        self.assertNotIn("Page: `", md)
        self.assertNotIn("Pages:", md)
        self.assertNotIn("not recorded", md)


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
        self.assertEqual(pins[0]["route"], "/settings/billing")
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
        # A name that only starts like a loopback address is another site.
        for origin in ("http://127.evil.example", "http://127.0.0.1.evil.example", "http://localhost.evil.example"):
            r, _ = self.request("OPTIONS", "/api/feedback", headers={"Origin": origin, "Access-Control-Request-Method": "POST"}, write=False)
            self.assertEqual((r.status, r.getheader("Access-Control-Allow-Origin")), (403, None), origin)
        for origin in ("http://127.0.0.2:5173", "http://[::1]:5173"):
            r, _ = self.request("OPTIONS", "/api/feedback", headers={"Origin": origin, "Access-Control-Request-Method": "POST"}, write=False)
            self.assertEqual((r.status, r.getheader("Access-Control-Allow-Origin")), (204, origin))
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
        with unittest.mock.patch.object(si.util, "WEB", web):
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
        for host in ("evil.example:7777", "127.evil.example:8877", "127.0.0.1.evil.example"):
            r, _ = self.request("GET", "/api/items", headers={"Host": host}, write=False)
            self.assertEqual(r.status, 403, host)
        for host in ("localhost:9999", "127.0.0.2:8877", "[::1]:8877"):
            r, _ = self.request("GET", "/api/items", headers={"Host": host}, write=False)
            self.assertEqual(r.status, 200, host)
        r, _ = self.request("GET", "/f/../../../etc/passwd", write=False)
        self.assertEqual(r.status, 404)
        r, _ = self.request("GET", "/f/%2e%2e/%2e%2e/etc/hosts", write=False)
        self.assertEqual(r.status, 404)
        r, body = self.request("POST", "/api/inbox", b"<svg/>", {"Content-Type": "image/svg+xml"})
        self.assertEqual(r.status, 400)
        self.assertIn(b"not a PNG", body)
        r, _ = self.request("POST", "/api/thumb/0123456789ab", png())
        self.assertEqual(r.status, 404)

    def test_every_spelling_of_a_loopback_bind_address_checks_the_host(self):
        for bind in ("127.0.0.1", "127.1", "::1", "0:0:0:0:0:0:0:1"):
            # Only the spelling matters here, so the test needs no IPv6.
            server = si.Server(("127.0.0.1", 0), si.make_handler(self.store, bind, 0))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for host, status in (("evil.example", 403), ("127.evil.example:8877", 403), ("localhost:8877", 200), ("[::1]:8877", 200), ("[0:0:0:0:0:0:0:1]:8877", 200)):
                    with self.subTest(bind=bind, host=host):
                        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
                        conn.request("GET", "/api/items", headers={"Host": host})
                        self.assertEqual(conn.getresponse().status, status)
                        conn.close()
            finally:
                server.shutdown()
                server.server_close()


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

    def test_only_the_batch_page_reopens_a_declined_pin(self):
        self.store.set_pin(self.folder, 1, "declined", "Out of scope.")
        r, data = self.answer({"id": self.item["id"], "pin": 1, "text": "Do it"}, origin="http://localhost:3000")
        self.assertEqual(r.status, 403, data)
        self.assertEqual(self.store.read_feedback(self.folder)[1]["pins"]["1"]["status"], "declined")
        r, data = self.answer({"id": self.item["id"], "pin": 1, "text": "Do it: the spec has it."}, query="?deliver=0")
        self.assertEqual(r.status, 200, data)
        self.assertNotIn("delivery", data)
        self.assertEqual((data["entry"]["status"], [m["from"] for m in data["entry"]["thread"]]), ("open", ["agent", "user"]))
        self.assertEqual(self.handed, [])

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


# Run by DeclinedTest in separate processes: wait for the go file, then add
# `count` replies to one pin through the store, as `feedback --pin` does.
CONTEND = """
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import screenshot_inbox as si
folder, go, tag, count = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], int(sys.argv[5])
store = si.Store(folder.parent.parent)
while not go.exists():
    time.sleep(0.001)
for k in range(count):
    store.set_pin(folder, 1, None, f"{tag}-{k}")
"""


class DeclinedTest(unittest.TestCase):
    """An agent can close a pin without fixing it, with a reason; the user
    can reopen it. Status writes from the CLI and the server never lose each
    other's entries."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.data = self.tmp / "data"
        self.store = si.Store(si.ensure_root(self.data))
        self.folder = self.store.feedback / "F1"
        self.store.add_feedback(batch(), "http://localhost:5173")

    def run_cli(self, *args, **kw):
        env = {**os.environ, "SCREENSHOT_INBOX_DIR": str(self.data), "SCREENSHOT_INBOX_PORT": "9"}
        env.pop("CLAUDECODE", None)
        return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=self.tmp, env=env, capture_output=True, text=True, **kw)

    def files(self):
        return {p.name: p.read_bytes() for p in self.folder.iterdir()}

    def test_declining_needs_a_reason_and_keeps_it(self):
        before = self.files()
        for reply in (None, "", "   \n "):
            with self.assertRaisesRegex(si.UserError, "declining pin 1 needs a reason"):
                self.store.set_pin(self.folder, 1, "declined", reply)
        for extra in ([], ["--reply", "  "]):
            r = self.run_cli("feedback", "F1", "--pin", "1", "--status", "declined", *extra)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("declining pin 1 needs a reason", r.stderr)
        after = self.files()
        after.pop(".lock", None)
        self.assertEqual(after, before, "a refused decline writes nothing")

        r = self.run_cli("feedback", "F1", "--pin", "1", "--status", "declined", "--reply", " The design system fixes this padding. ")
        self.assertEqual((r.returncode, r.stdout), (0, "F1 pin 1: declined — The design system fixes this padding.\n"), r.stderr)
        _, status = self.store.read_feedback(self.folder)
        entry = status["pins"]["1"]
        self.assertEqual(entry["status"], "declined")
        self.assertEqual([(m["from"], m["text"]) for m in entry["thread"]], [("agent", "The design system fixes this padding.")])
        self.assertEqual(self.store.snapshot()[0]["feedback"][0]["pins"][0]["status"], "declined")

    def test_reading_writes_nothing(self):
        self.store.set_pin(self.folder, 1, "declined", "No.")
        before = self.files()
        mtimes = {p.name: p.stat().st_mtime_ns for p in self.folder.iterdir()}
        self.assertEqual(self.run_cli("feedback", "F1").returncode, 0)          # a pipe
        self.assertEqual(self.run_cli("feedback", "F1", "--json").returncode, 0)
        self.assertEqual(self.run_cli("feedback", "latest").returncode, 0)
        self.assertEqual(self.run_cli("feedback", "list").returncode, 0)
        import pty
        main, sub = pty.openpty()                                            # a terminal
        out = []
        def drain():
            try:
                while chunk := os.read(main, 4096):
                    out.append(chunk)
            except OSError:
                pass
        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            r = subprocess.run(
                [sys.executable, str(SCRIPT), "feedback", "F1"], cwd=self.tmp, stdout=sub, stderr=sub,
                env={**os.environ, "SCREENSHOT_INBOX_DIR": str(self.data)}, timeout=30)
            self.assertEqual(r.returncode, 0)
        finally:
            os.close(sub)
            reader.join(5)
            os.close(main)
        self.assertIn(b"# Feedback F1", b"".join(out))
        self.assertEqual(self.files(), before)
        self.assertEqual({p.name: p.stat().st_mtime_ns for p in self.folder.iterdir()}, mtimes)

    def test_counts_and_markdown_tell_done_from_declined(self):
        def batch_with(statuses):
            pins = [{"n": i + 1, "note": f"pin {i + 1}", "tag": "p", "selector": f"#p{i + 1}"} for i in range(len(statuses))]
            item = self.store.add_feedback(batch(pins=pins, shapes=[]), "http://localhost:5173")
            folder = Path(item["path"])
            for i, st in enumerate(statuses):
                if st != "open":
                    self.store.set_pin(folder, i + 1, st, f"reply {i + 1}")
            return item["label"], folder

        cases = [
            (["done", "done"], "2 pins, done", "Every pin is done."),
            (["declined", "declined"], "2 pins, declined", "Every pin was declined; nothing is left to change unless the user reopens one."),
            (["done", "declined", "done"], "3 pins, 2 done, 1 declined", "Every pin is closed: 2 done, 1 declined; nothing is left to change unless the user reopens one."),
            (["open", "question", "declined"], "3 pins, 2 open, 1 declined", "For each pin that is not done or declined"),
            (["open", "question"], "2 pins, 2 open", "--status declined --reply"),
        ]
        labels = []
        for statuses, listed, closing in cases:
            label, folder = batch_with(statuses)
            labels.append((label, listed))
            md = si.feedback_markdown(folder, *self.store.read_feedback(folder))
            self.assertIn(closing, md, statuses)
            if "declined" in statuses:
                self.assertNotIn("Every pin is done", md)
                self.assertIn("· declined", md)
        # The batch from setUp has no status.json at all (from before).
        listing = self.run_cli("feedback", "list").stdout
        self.assertRegex(listing, r"(?m)^F1 +just now +2 pins, 2 open ")
        for label, listed in labels:
            self.assertRegex(listing, rf"(?m)^{label} +just now +{re.escape(listed)} ", listing)

    def test_list_lines_up_the_pages_whatever_the_counts(self):
        pins = [{"n": i + 1, "note": f"pin {i + 1}", "tag": "p", "selector": f"#p{i + 1}"} for i in range(3)]
        folder = Path(self.store.add_feedback(batch(pins=pins, shapes=[]), "http://localhost:5173")["path"])
        self.store.set_pin(folder, 1, "declined", "No.")
        self.store.set_pin(folder, 2, "done", "Yes.")
        self.store.add_feedback(batch(pins=[], shapes=[], note="Just a note"), "http://localhost:5173")
        lines = self.run_cli("feedback", "list").stdout.splitlines()
        self.assertEqual(len(lines), 3, lines)
        self.assertTrue(any("3 pins, 1 open, 1 declined" in l for l in lines), lines)
        self.assertEqual({l.index("localhost:5173") for l in lines}, {lines[0].index("localhost:5173")}, "\n".join(lines))

    def test_a_new_state_drops_the_reply_about_the_old_one(self):
        self.store.set_pin(self.folder, 1, "declined", "The design system fixes this padding.")
        entry = self.store.set_pin(self.folder, 1, "done", None)
        self.assertNotIn("reply", entry)
        self.assertEqual([m["text"] for m in entry["thread"]], ["The design system fixes this padding."])
        meta, status = self.store.read_feedback(self.folder)
        pin = self.store._feedback_summary(self.folder, meta, status)["pins"][0]
        self.assertEqual((pin["status"], pin["reply"]), ("done", ""))
        r = self.run_cli("feedback", "F1", "--pin", "1", "--status", "done")
        self.assertEqual(r.stdout, "F1 pin 1: done\n", r.stderr)

        # The same state again, or a reply with it, keeps or replaces the reply.
        self.store.set_pin(self.folder, 1, "question", "Which blue?")
        self.assertEqual(self.store.set_pin(self.folder, 1, "question", None)["reply"], "Which blue?")
        self.assertEqual(self.store.set_pin(self.folder, 1, "done", "Brand blue now")["reply"], "Brand blue now")

        # A reply written before threads moves into the thread before it goes.
        si.write_json(self.folder / "status.json", {"pins": {"2": {"status": "question", "reply": "Which button?"}}})
        entry = self.store.set_pin(self.folder, 2, "done", None)
        self.assertNotIn("reply", entry)
        self.assertEqual([(m["from"], m["text"]) for m in entry["thread"]], [("agent", "Which button?")])

    def test_a_batch_cleared_during_an_update_is_a_one_line_error(self):
        gone = "feedback F1 was cleared or deleted: it is no longer in the inbox"
        read = self.store.read_feedback
        elsewhere = self.tmp / "moved"

        # Moved after the read, before status.json is written.
        def read_then_move(folder):
            out = read(folder)
            shutil.move(str(folder), str(elsewhere))
            return out
        self.store.read_feedback = read_then_move
        with self.assertRaisesRegex(si.UserError, gone):
            self.store.set_pin(self.folder, 1, "done", "fixed")
        with self.assertRaisesRegex(si.UserError, gone):
            self.store.answer_pin(self.folder, 1, "still wrong")     # gone before the lock
        self.assertFalse(self.folder.exists(), "no half-empty batch is left behind")
        shutil.move(str(elsewhere), str(self.folder))
        self.store.read_feedback = read

        # Through the server: the page gets a 400 with the reason.
        server = si.Server(("127.0.0.1", 0), si.make_handler(self.store, "127.0.0.1", 0, None))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        item_id = self.store.snapshot()[0]["feedback"][0]["id"]
        find = self.store.feedback_by_id
        def find_then_clear(item_id):                                # cleared between lookup and answer
            item = find(item_id)
            self.store.clear_feedback()
            return item
        self.store.feedback_by_id = find_then_clear
        conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        conn.request("POST", "/api/feedback/answer", json.dumps({"id": item_id, "pin": 1, "text": "Do it"}),
                     {"X-Screenshot-Inbox": "1", "Content-Type": "application/json", "Origin": "http://localhost:5173"})
        r = conn.getresponse()
        body = json.loads(r.read())
        conn.close()
        self.assertEqual((r.status, body["error"]), (400, gone))

        # Any other missing file is still a real error.
        self.store.feedback_by_id = find
        folder = Path(self.store.add_feedback(batch(), "http://localhost:5173")["path"])
        def lose_status(folder):
            out = read(folder)
            (folder / "status.json").unlink(missing_ok=True)
            folder.joinpath("status.json").mkdir()                    # the write cannot replace it
            return out
        self.store.read_feedback = lose_status
        with self.assertRaises(OSError) as cm:
            self.store.set_pin(folder, 1, "done", "fixed")
        self.assertNotIsInstance(cm.exception, si.UserError)

    def test_reopening_a_declined_pin_keeps_the_reason(self):
        self.store.set_pin(self.folder, 1, "declined", "Out of scope for this page.")
        self.store.answer_pin(self.folder, 1, "It is in scope: the spec says so.")
        _, status = self.store.read_feedback(self.folder)
        entry = status["pins"]["1"]
        self.assertEqual(entry["status"], "open")
        self.assertEqual([m["from"] for m in entry["thread"]], ["agent", "user"])
        self.assertEqual(entry["thread"][0]["text"], "Out of scope for this page.")
        md = si.feedback_markdown(self.folder, *self.store.read_feedback(self.folder))
        self.assertIn("- The user answered you: act on their answer, then record the pin again", md)

    def test_cli_and_server_writes_from_many_processes_lose_nothing(self):
        # Four processes add replies through the store while the server, in
        # this process, takes the user's answers on the same pin. Every
        # entry must end up in the thread.
        server = si.Server(("127.0.0.1", 0), si.make_handler(self.store, "127.0.0.1", 0, None))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        item_id = self.store.snapshot()[0]["feedback"][0]["id"]
        go = self.tmp / "go"
        script = self.tmp / "contend.py"
        script.write_text(CONTEND)
        procs, writers, count, answers = [], 4, 25, 25
        for w in range(writers):
            procs.append(subprocess.Popen([sys.executable, "-B", str(script), str(SCRIPT.parent), str(self.folder), str(go), f"cli{w}", str(count)]))

        def answer_all():
            conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=10)
            while not go.exists():
                time.sleep(0.001)
            for k in range(answers):
                conn.request("POST", "/api/feedback/answer", json.dumps({"id": item_id, "pin": 1, "text": f"user-{k}"}),
                             {"X-Screenshot-Inbox": "1", "Content-Type": "application/json", "Origin": "http://localhost:5173"})
                r = conn.getresponse()
                r.read()
                self.assertEqual(r.status, 200)
            conn.close()

        t = threading.Thread(target=answer_all)
        t.start()
        time.sleep(0.5)                      # let every process reach the go file
        go.touch()
        t.join(60)
        for p in procs:
            self.assertEqual(p.wait(60), 0)
        _, status = self.store.read_feedback(self.folder)
        texts = [m["text"] for m in status["pins"]["1"]["thread"]]
        want = {f"cli{w}-{k}" for w in range(writers) for k in range(count)} | {f"user-{k}" for k in range(answers)}
        self.assertEqual(len(texts), len(want), f"lost {len(want) - len(set(texts))} of {len(want)} entries")
        self.assertEqual(set(texts), want)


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
