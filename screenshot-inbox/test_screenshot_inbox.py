"""Tests for screenshot_inbox.py: naming, image headers, git detection, the
store, the command line and the HTTP API."""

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
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import screenshot_inbox as si  # noqa: E402

SCRIPT = Path(__file__).resolve().parent / "screenshot_inbox.py"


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


if __name__ == "__main__":
    unittest.main()
