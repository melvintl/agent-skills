#!/usr/bin/env python3
"""Screenshot Inbox: pass screenshots between you and your coding agents on a
remote dev box, through a small web page you open over an SSH tunnel.

  screenshot-inbox                     serve the web page on 127.0.0.1:8877
  screenshot-inbox push IMAGE... ...   publish agent screenshots with metadata
  screenshot-inbox list [--inbox]      list screenshots
  screenshot-inbox path C              print the file of inbox screenshot C
  screenshot-inbox feedback F3         print annotations sent from the browser
  screenshot-inbox feedback list       list them (--here: from this checkout); also `feedback latest`
  screenshot-inbox questions REPORT    print the user's questions on a whiteboard report
  screenshot-inbox review REPORT [R1]  print a review of a whiteboard report; --c N --status to answer
  screenshot-inbox plan FILE [--gate]  put a plan up for review; `plan P7` prints the user's notes
  screenshot-inbox prune --older-than 7d

Standard library only (Python 3.10+). Data lives in $SCREENSHOT_INBOX_DIR,
default /tmp/screenshot-inbox; the port comes from $SCREENSHOT_INBOX_PORT,
default 8877. Whiteboard reports are read from $WHITEBOARD_DIR, default
~/.cache/whiteboard (where the whiteboard skill writes them).

Layout of the data directory:

  inbox/<label>.<ext> + <label>.json      what you pasted: A, B, C...
  inbox/.next                             the next label's index
  archive/<stamp>/                        cleared inboxes (and cleared feedback and plans)
  agent/<repo>/<worktree>/<stamp>-<kind>-<slug>.<ext> + .json
  feedback/F<n>/batch.json + screenshot.png   annotations sent by annotate.js
  feedback/F<n>/status.json               the agent's status and reply per pin, and
                                          the conversation with the user about it
  feedback/.next                          the next batch's number
  plans/P<n>/plan.json + v<k>.md          a plan under review: its source, versions,
                                          and the user's decision and notes per version
  plans/P<n>/thumb-v<k>.png               a picture's thumbnail for its card, drawn by the plan page
  plans/.next                             the next plan's number
  .thumbs/<id>                            thumbnails, made by the browser

A whiteboard report keeps the user's questions about it, and the agent's
answers, next to it: <whiteboard dir>/<repo>/<report>/questions.json. They
belong to the commit the report was made from; when the report is made again
from another, the next question moves them to questions-<commit>.json.
Reviews (comments on its lines and pins, sent as R1, R2…) and the agent's
verdicts live in reviews.json next to it, and move the same way.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import contextlib
import errno
import fcntl
import gzip
import hashlib
import ipaddress
import json
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from inboxapp import util
from inboxapp.plans import Plans, cmd_plan, cmd_plan_guard, cmd_plan_hook, plans_get, plans_post
from inboxapp.util import (
    DEFAULT_PORT,
    ID_RE,
    MAX_FIELD,
    WEB_FILES,
    UserError,
    _HTTPError,
    _quote,
    ago,
    check_pages,
    checkout_of,
    data_dir,
    default_port,
    detect_agent,
    ensure_root,
    epoch_ms,
    git_context,
    is_latest,
    new_id,
    now_iso,
    read_page,
    server_running,
    write_atomic,
    write_json,
)

# Re-exported for the tests, which import this module as `si`.
from inboxapp.plans import (  # noqa: F401
    MAX_PLAN,
    MAX_PLAN_THUMB,
    mermaid_nodes,
    plan_footprint,
    plan_guard,
    plan_hook_waiting,
    plan_markdown,
    plan_prompt,
    plan_spec,
    plan_spec_checks,
    plan_spec_diff,
    plan_split,
    plan_status,
    plan_targets,
)

MAX_IMAGE = 50 * 1024 * 1024
MAX_THUMB = 4 * 1024 * 1024
MAX_TITLE = 60
MAX_NOTE = 500
KINDS = ("mock", "live")
TYPES = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
# Every request that changes something must carry this header. A web page on
# another origin cannot add it without a CORS preflight, which we never grant.
WRITE_HEADER = "X-Screenshot-Inbox"
LABEL_RE = re.compile(r"[A-Z]+")
FEEDBACK_RE = re.compile(r"F([1-9][0-9]{0,5})")
MAX_FEEDBACK = 64 * 1024 * 1024
MAX_REPLY = 2000
# open: for the agent to do; question: the agent asked, waiting for the user;
# done and declined (with a reason) close the pin, until the user reopens it.
PIN_STATUSES = ("open", "done", "question", "declined")
CLOSED_STATUSES = ("done", "declined")
# The browser overlay, served at /annotate.js for apps on other localhost ports.
ANNOTATE_JS = Path(__file__).resolve().parent / "annotate" / "annotate.js"
# Paths a page on another localhost port may call (see Handler._cors_origin).
CORS_PATHS = ("/api/feedback", "/api/feedback/status", "/api/feedback/answer")
# Whiteboard reports are served at /wb/<repo>/<report>/; these parts name them.
REPORT_PART_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,199}")
# The files of a report the page serves, and their types.
REPORT_FILES = {"index.html": "text/html; charset=utf-8", "screenshot.png": "image/png", "screenshot-deep.png": "image/png"}
MAX_QUESTIONS = 500


# ---------------------------------------------------------------- settings


def whiteboard_dir() -> Path:
    """Where the whiteboard skill writes its reports, as <repo>/<report>/."""
    if os.environ.get("WHITEBOARD_DIR"):
        return Path(os.environ["WHITEBOARD_DIR"]).expanduser()
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "whiteboard"


# ------------------------------------------------------------------ images


def sniff(data: bytes) -> str | None:
    """The image type from its first bytes, or None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def image_size(data: bytes, ext: str) -> tuple[int, int]:
    """Width and height read from the header, or (0, 0) if unreadable."""
    try:
        if ext == "png":
            return struct.unpack(">II", data[16:24])
        if ext == "gif":
            return struct.unpack("<HH", data[6:10])
        if ext == "webp":
            return _webp_size(data)
        if ext == "jpg":
            return _jpeg_size(data)
    except (struct.error, IndexError, ValueError):
        pass
    return (0, 0)


def _webp_size(data: bytes) -> tuple[int, int]:
    chunk = data[12:16]
    if chunk == b"VP8 ":
        w, h = struct.unpack("<HH", data[26:30])
        return (w & 0x3FFF, h & 0x3FFF)
    if chunk == b"VP8L":
        bits = int.from_bytes(data[21:25], "little")
        return ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    if chunk == b"VP8X":
        return (int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1)
    return (0, 0)


def _jpeg_size(data: bytes) -> tuple[int, int]:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker == 0xFF:
            i += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        (length,) = struct.unpack(">H", data[i + 2 : i + 4])
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">HH", data[i + 5 : i + 9])
            return (w, h)
        i += 2 + length
    return (0, 0)


# ------------------------------------------------------------------ naming


def label_for(n: int) -> str:
    """0 -> A, 25 -> Z, 26 -> AA."""
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def label_index(label: str) -> int:
    n = 0
    for ch in label:
        n = n * 26 + ord(ch) - 64
    return n - 1


def slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:48].rstrip("-") or "screenshot"


def path_part(name: str) -> str:
    """A repo or worktree name made safe as one path component."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.") or "_"


def parse_duration(text: str) -> float:
    """'90s', '15m', '4h', '7d', '2w' -> seconds."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhdw])\s*", text.lower())
    if not m:
        raise UserError(f"not a duration: {text!r} (use e.g. 30m, 4h, 7d)")
    return float(m[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[m[2]]


def clamp(value, depth: int = 0):
    """JSON from a browser, bounded: strings of at most MAX_FIELD characters,
    lists of at most 2000 items, no deep nesting and only finite numbers."""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value[:MAX_FIELD]
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    if depth >= 8:
        return None
    if isinstance(value, list):
        return [clamp(v, depth + 1) for v in value[:2000]]
    if isinstance(value, dict):
        return {str(k)[:64]: clamp(v, depth + 1) for k, v in list(value.items())[:200]}
    return None


def loopback_host(host: str) -> bool:
    """True for localhost and loopback addresses. A name is never matched by
    its prefix: anyone can register 127.evil.example."""
    if host in LOOPBACK:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def loopback_origin(origin: str) -> bool:
    """True for http(s)://localhost:PORT, 127.x.x.x or [::1]: a page on this
    machine, or forwarded to it over SSH."""
    try:
        u = urlsplit(origin)
        host = u.hostname or ""
    except ValueError:
        return False
    return u.scheme in ("http", "https") and loopback_host(host)


def source_text(source) -> str:
    """{"file": "src/App.tsx", "line": 4, "column": 7} -> "src/App.tsx:4:7"."""
    if not isinstance(source, dict) or not source.get("file"):
        return ""
    out = str(source["file"])
    for key in ("line", "column"):
        value = source.get(key)
        if not isinstance(value, int) or isinstance(value, bool):
            break
        out += f":{value}"
    return out


def route_of(url: str) -> str:
    """The page an overlay pin or drawing belongs to, as annotate.js's
    routeOf() computes it: the URL's path, plus its hash when a hash router
    owns it ("#/..." or "#!/..."), without any query. "" when the URL is not
    an http(s) URL."""
    try:
        u = urlsplit(str(url or ""))
    except ValueError:
        return ""
    if u.scheme not in ("http", "https") or not u.netloc:
        return ""
    route = u.path or "/"
    if u.fragment.startswith(("/", "!/")):
        route += "#" + u.fragment.split("?", 1)[0]
    return route


def _origin(url: str) -> str:
    try:
        u = urlsplit(str(url or ""))
        return f"{u.scheme}://{u.netloc}".lower() if u.scheme in ("http", "https") and u.netloc else ""
    except ValueError:
        return ""


def item_route(item: dict, batch_url: str, *, legacy_url: bool = True) -> str | None:
    """The route of a pin or drawing in a batch. Its own `route` when it has
    one; for older batches, a pin's own `url` (only if it is on the batch's
    origin), else the batch URL. A drawing from before routes were recorded
    has none: None, not a guess (legacy_url=False)."""
    route = item.get("route")
    if isinstance(route, str) and route.startswith("/") and route.isprintable():
        return route
    if not legacy_url:
        return None
    url = item.get("url")
    if isinstance(url, str) and url and _origin(url) == _origin(batch_url) and route_of(url):
        return route_of(url)
    return route_of(batch_url) or None


@contextlib.contextmanager
def feedback_lock(folder: Path):
    """Hold feedback/F<n>/.lock while reading and rewriting status.json. The
    agent's CLI and the server (the user's answers) are separate processes,
    so the in-process Store.lock alone would let one lose the other's update.
    The same convention as a plan's lock (inboxapp/plans.py)."""
    with open(folder / ".lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def pin_counts(statuses) -> str:
    """How far a batch's pins are, for `feedback list`: "2 open", "done",
    "declined", "1 open, 1 declined" or "2 done, 1 declined". Questions count
    as open: the pin is not settled."""
    statuses = list(statuses)
    left = sum(s not in CLOSED_STATUSES for s in statuses)
    done, declined = statuses.count("done"), statuses.count("declined")
    if left:
        return f"{left} open" + (f", {declined} declined" if declined else "")
    if not declined:
        return "done"
    return "declined" if not done else f"{done} done, {declined} declined"


def pin_number(pin: dict, index: int) -> int:
    n = pin.get("n")
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else index + 1


# --------------------------------------------------------------------- git


def batch_home(ctx: dict) -> str:
    """Where a feedback batch's app is served from: its checkout, or its Vite
    root when that is not in git. Empty when the batch does not say."""
    return str(ctx.get("toplevel") or ctx.get("root") or "")


def same_checkout(ctx: dict, here: Path) -> bool | None:
    """Whether a batch (its context, or its summary) came from the checkout
    `here`; None when the batch does not say where it came from."""
    if ctx.get("toplevel"):
        return Path(str(ctx["toplevel"])).resolve() == here
    if ctx.get("root"):
        root = Path(str(ctx["root"])).resolve()
        return root == here or root.is_relative_to(here) or here.is_relative_to(root)
    return None


# --------------------------------------------------------- whiteboard


def _mtime(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def report_meta(folder: Path) -> dict:
    """What `wb.py collect` recorded about the change: repo (the checkout's
    path), repo_name, base, head, head_sha."""
    meta = _load_json(folder / "hunks.json").get("meta")
    return meta if isinstance(meta, dict) else {}


def report_version(folder: Path) -> str:
    """The change a report describes: its head commit, or for uncommitted
    work (no head_sha) a hash of its diff."""
    sha = report_meta(folder).get("head_sha")
    if sha:
        return str(sha)
    try:
        return "diff-" + hashlib.sha1((folder / "hunks.json").read_bytes()).hexdigest()[:12]
    except OSError:
        return ""


def report_summary(folder: Path, report_id: str) -> dict:
    """A report as the Whiteboard tab lists it."""
    spec, meta = _load_json(folder / "spec.json"), report_meta(folder)
    verdict = spec.get("verdict") if isinstance(spec.get("verdict"), dict) else {}
    qs = read_questions(folder)
    shot = _mtime(folder / "screenshot.png")
    url = "/wb/" + quote(report_id) + "/"
    return {
        "id": report_id,
        "section": "whiteboard",
        "path": str(folder),
        "url": url,
        "project": str(meta.get("repo_name") or folder.parent.name),
        "checkout": str(meta.get("repo") or ""),
        "base": str(meta.get("base") or ""),
        "head": str(meta.get("head") or folder.name),
        "head_sha": str(meta.get("head_sha") or ""),
        "title": str(spec.get("title") or folder.name),
        "tagline": str(spec.get("tagline") or ""),
        "risk": str(spec.get("risk") or ""),
        "call": str(verdict.get("call") or ""),
        "t": _mtime(folder / "index.html") // 1_000_000,
        "shot": f"{url}screenshot.png?v={shot:x}" if shot else None,
        "questions": len(qs),
        "waiting": sum(q["waiting"] for q in qs),
    }


def _question(raw: dict) -> dict:
    thread = pin_thread(raw)
    n = raw["n"]
    return {
        "n": n,
        "label": f"Q{n}",
        "target": str(raw.get("target") or "report"),
        "title": str(raw.get("title") or ""),
        "context": str(raw.get("context") or ""),
        "thread": thread,
        "waiting": bool(thread) and thread[-1]["from"] == "user",
        "created_at": str(raw.get("created_at") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
    }


def _stale(data: dict, folder: Path) -> bool:
    """Whether questions.json was written for another version of the report:
    its pins and chapters, and so the questions' targets, may differ. Files
    from before versions were recorded count as current."""
    return bool(data.get("version")) and data["version"] != report_version(folder)


def read_questions(folder: Path) -> list[dict]:
    """The user's questions about the report as it is now, oldest first. A
    question is waiting while the user spoke last."""
    data = _load_json(folder / "questions.json")
    qs = data.get("questions")
    if not isinstance(qs, list) or _stale(data, folder):
        return []
    return [_question(q) for q in qs if isinstance(q, dict) and type(q.get("n")) is int]


@contextlib.contextmanager
def questions_lock(folder: Path):
    """The server writes the user's questions and the CLI the agent's
    answers, to one questions.json."""
    with open(folder / ".questions.lock", "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def add_message(folder: Path, who: str, text: str, n: int | None = None, target: str = "",
                title: str = "", context: str = "") -> dict:
    """Add the user's (who="user") or the agent's message to question n, or,
    without n, start question Q<max+1> about target ("pin:3", "verdict",
    "ch:<id>" or "report"). Returns the question."""
    text = text.strip()[:MAX_FIELD]
    if not text:
        raise UserError("the message is empty")
    with questions_lock(folder):
        path = folder / "questions.json"
        old = _load_json(path)
        if _stale(old, folder):
            # Keep the old conversation, out of the way of the new report.
            path.rename(folder / f"questions-{str(old['version'])[:12]}.json")
        qs = read_questions(folder)
        if n is None:
            if who != "user":
                raise UserError("only the user starts a question")
            if len(qs) >= MAX_QUESTIONS:
                raise UserError(f"this report has {MAX_QUESTIONS} questions already")
            q = {"n": max((q["n"] for q in qs), default=0) + 1, "target": target.strip()[:200] or "report",
                 "title": title.strip()[:300], "context": context.strip()[:MAX_FIELD], "thread": [], "created_at": now_iso()}
            qs.append(q)
        else:
            q = next((q for q in qs if q["n"] == n), None)
            if not q:
                have = ", ".join(f"Q{q['n']}" for q in qs) or "none"
                raise UserError(f"the report has no question Q{n} (questions: {have})")
        q["thread"] = [*q["thread"], {"from": who, "text": text, "at": now_iso()}]
        q["updated_at"] = now_iso()
        keep = ("n", "target", "title", "context", "thread", "created_at", "updated_at")
        write_json(path, {"version": report_version(folder), "questions": [{k: x[k] for k in keep} for x in qs]})
        return _question(q)


def question_prompt(folder: Path, n: int, follow_up: bool = False) -> str:
    """What reaches the agent when the user asks about a report."""
    what = f"answer my follow-up on question Q{n}" if follow_up else f"answer question Q{n}"
    return f"Use the whiteboard skill: {what} on the report in {folder}"


# ---------------------------------------------------------- whiteboard review
# A review is a batch of comments on a report's code lines and pins, sent at
# once as R1, R2… It lives in reviews.json next to questions.json, tied to the
# report's commit the same way, and reaches the agent the same way. Unlike a
# question, a review may lead to code changes, but only after the agent has
# given every comment a verdict.

REVIEW_KINDS = ("change", "concern", "nit")
# will-change: agreed, not changed yet. The other three are what the reader
# asked for: done (with a commit or file:line), not-a-bug (with evidence) and
# question (the agent needs the user's input).
VERDICTS = ("will-change", "done", "not-a-bug", "question")
MAX_REVIEWS = 200
MAX_COMMENTS = 100
LINES_RE = re.compile(r"L([1-9][0-9]{0,6})(?:-([1-9][0-9]{0,6}))?")
PIN_TARGET_RE = re.compile(r"pin:[1-9][0-9]{0,3}")
# What a done verdict must point at: a commit, or a file:line.
CHANGE_REF_RE = re.compile(r"\b[0-9a-f]{7,40}\b|[\w./-]+\.[\w]+:L?[0-9]+")


def _comment(raw: dict) -> dict:
    thread = pin_thread(raw)
    status = raw.get("status") if raw.get("status") in VERDICTS else "open"
    n = raw["n"]
    return {
        "n": n,
        "label": f"C{n}",
        "kind": raw.get("kind") if raw.get("kind") in REVIEW_KINDS else "change",
        "target": str(raw.get("target") or "lines"),
        "file": str(raw.get("file") or ""),
        "lines": str(raw.get("lines") or ""),
        "side": "old" if raw.get("side") == "old" else "new",
        "title": str(raw.get("title") or ""),
        "context": str(raw.get("context") or ""),
        "excerpt": str(raw.get("excerpt") or ""),
        "status": status,
        "thread": thread,
        "waiting": bool(thread) and thread[-1]["from"] == "user",
        "updated_at": str(raw.get("updated_at") or ""),
    }


def _review(raw: dict) -> dict:
    cs = raw.get("comments") if isinstance(raw.get("comments"), list) else []
    comments = [_comment(c) for c in cs if isinstance(c, dict) and type(c.get("n")) is int]
    return {
        "n": raw["n"],
        "label": f"R{raw['n']}",
        "summary": str(raw.get("summary") or ""),
        "comments": comments,
        "waiting": sum(c["waiting"] for c in comments),
        "created_at": str(raw.get("created_at") or ""),
        "updated_at": str(raw.get("updated_at") or ""),
    }


def read_reviews(folder: Path) -> list[dict]:
    """The user's reviews of the report as it is now, oldest first."""
    data = _load_json(folder / "reviews.json")
    rs = data.get("reviews")
    if not isinstance(rs, list) or _stale(data, folder):
        return []
    return [_review(r) for r in rs if isinstance(r, dict) and type(r.get("n")) is int]


def _write_reviews(folder: Path, rs: list[dict]) -> None:
    keep_c = ("n", "kind", "target", "file", "lines", "side", "title", "context", "excerpt", "status", "thread", "updated_at")
    out = [{"n": r["n"], "summary": r["summary"], "created_at": r["created_at"], "updated_at": r["updated_at"],
            "comments": [{k: c[k] for k in keep_c} for c in r["comments"]]} for r in rs]
    write_json(folder / "reviews.json", {"version": report_version(folder), "reviews": out})


def _new_comment(raw, n: int, files: set[str]) -> dict:
    """A comment as the page sends it, checked: on lines of a file in the
    report's diff, or on a pin."""
    if not isinstance(raw, dict):
        raise UserError("a comment must be an object")
    kind, text = str(raw.get("kind") or "").lower(), str(raw.get("text") or "").strip()[:MAX_FIELD]
    if kind not in REVIEW_KINDS:
        raise UserError(f"a comment's kind is one of {', '.join(REVIEW_KINDS)}")
    if not text:
        raise UserError("a comment is empty")
    c = {"n": n, "kind": kind, "file": "", "lines": "", "side": "new", "title": str(raw.get("title") or "").strip()[:300],
         "context": str(raw.get("context") or "").strip()[:MAX_FIELD], "excerpt": str(raw.get("excerpt") or "")[:MAX_FIELD],
         "status": "open", "thread": [{"from": "user", "text": text, "at": now_iso()}], "updated_at": now_iso()}
    target = str(raw.get("target") or "lines")
    if target == "lines":
        c["file"], c["lines"] = str(raw.get("file") or ""), str(raw.get("lines") or "")
        c["side"] = "old" if raw.get("side") == "old" else "new"
        m = LINES_RE.fullmatch(c["lines"])
        if not m or (m[2] and int(m[2]) < int(m[1])):
            raise UserError(f"lines are L12 or L12-18, not {c['lines'][:40]!r}")
        if files and c["file"] not in files:
            raise UserError(f"{c['file'][:200]!r} is not in the report's diff")
    elif not PIN_TARGET_RE.fullmatch(target):
        raise UserError('a comment is on "lines" or on "pin:N"')
    c["target"] = target
    return c


def add_review(folder: Path, comments: list, summary: str = "") -> dict:
    """Store the user's comments as review R<max+1>. Returns the review."""
    if not isinstance(comments, list) or not comments:
        raise UserError("a review needs at least one comment")
    if len(comments) > MAX_COMMENTS:
        raise UserError(f"a review has at most {MAX_COMMENTS} comments")
    files = {str(f.get("path")) for f in _load_json(folder / "hunks.json").get("files") or [] if isinstance(f, dict)}
    cs = [_new_comment(raw, i + 1, files) for i, raw in enumerate(comments)]
    # One lock for the report's questions and reviews.
    with questions_lock(folder):
        path = folder / "reviews.json"
        old = _load_json(path)
        if _stale(old, folder):
            path.rename(folder / f"reviews-{str(old['version'])[:12]}.json")
        rs = read_reviews(folder)
        if len(rs) >= MAX_REVIEWS:
            raise UserError(f"this report has {MAX_REVIEWS} reviews already")
        r = {"n": max((r["n"] for r in rs), default=0) + 1, "summary": str(summary or "").strip()[:MAX_FIELD],
             "comments": [_comment(c) for c in cs], "created_at": now_iso(), "updated_at": now_iso()}
        rs.append(r)
        _write_reviews(folder, rs)
        return _review(r)


def _find_review(rs: list[dict], n: int) -> dict:
    r = next((r for r in rs if r["n"] == n), None)
    if not r:
        raise UserError(f"the report has no review R{n} (reviews: {', '.join(r['label'] for r in rs) or 'none'})")
    return r


def review_reply(folder: Path, who: str, r: int, c: int, text: str, status: str | None = None) -> dict:
    """Add the user's reply, or the agent's verdict and reply, to comment c
    of review r. Returns the comment."""
    text = text.strip()[:MAX_FIELD]
    if not text:
        raise UserError("the reply is empty")
    if who == "agent" and status not in VERDICTS:
        raise UserError(f"a verdict is one of {', '.join(VERDICTS)}")
    with questions_lock(folder):
        rs = read_reviews(folder)
        review = _find_review(rs, r)
        comment = next((x for x in review["comments"] if x["n"] == c), None)
        if not comment:
            raise UserError(f"review R{r} has no comment C{c} (comments: C1-C{len(review['comments'])})")
        if who == "agent" and status == "done":
            # Verdicts first: nothing is done while a comment still has none.
            pending = [x["label"] for x in review["comments"] if x["status"] == "open" and x["n"] != c]
            if pending:
                raise UserError(f"give {', '.join(pending)} a verdict first (will-change, not-a-bug or question): "
                                "a review gets every verdict before any code changes")
            if not CHANGE_REF_RE.search(text):
                raise UserError("a done reply names the change: a commit, or a file:line")
        if who == "agent":
            comment["status"] = status
        comment["thread"] = [*comment["thread"], {"from": who, "text": text, "at": now_iso()}]
        comment["updated_at"] = review["updated_at"] = now_iso()
        _write_reviews(folder, rs)
        return _comment(comment)


def review_prompt(folder: Path, r: int, c: int | None = None) -> str:
    """What reaches the agent when the user sends a review, or replies on one."""
    what = f"answer my reply on comment C{c} of review R{r}" if c else f"address review R{r}"
    return f"Use the whiteboard skill: {what} on the report in {folder}"


def post_review(folder: Path, body: dict) -> tuple[int, dict]:
    """POST /api/wb/review: {"comments": [...], "summary"} sends a new
    review; {"r": N, "c": M, "text"} replies on a comment."""
    r, c = body.get("r"), body.get("c")
    if r is None:
        review = add_review(folder, body.get("comments"), str(body.get("summary") or ""))
        return 201, {"review": review, "prompt": review_prompt(folder, review["n"])}
    if type(r) is not int or type(c) is not int:
        raise UserError("a reply names its review and comment: r and c are numbers")
    comment = review_reply(folder, "user", r, c, str(body.get("text") or ""))
    return 200, {"review": _find_review(read_reviews(folder), r), "comment": comment, "prompt": review_prompt(folder, r, c)}


# ------------------------------------------------------------------- store


class Store:
    """The data directory. Metadata files are the source of truth; reads are
    cached by file mtime so a poll over hundreds of screenshots stays cheap."""

    def __init__(self, root: Path, whiteboards: Path | None = None):
        self.root = root
        # Where whiteboard reports live, <repo>/<report>/; None lists none.
        self.whiteboards = whiteboards
        self.inbox = root / "inbox"
        self.agent = root / "agent"
        self.archive = root / "archive"
        self.feedback = root / "feedback"
        self.thumbs = root / ".thumbs"
        self.plans = Plans(root)
        self.lock = threading.RLock()
        self._cache: dict[Path, tuple[int, dict]] = {}
        # feedback/F<n>/ -> ((batch.json mtime, status.json mtime), summary)
        self._fcache: dict[Path, tuple[tuple[int, int], dict]] = {}
        # whiteboard report folder -> (file mtimes, summary)
        self._wcache: dict[Path, tuple[tuple, dict]] = {}

    # reading

    def _meta_files(self):
        if self.inbox.is_dir():
            for p in self.inbox.glob("*.json"):
                yield "inbox", p
        if self.agent.is_dir():
            for p in self.agent.glob("*/*/*.json"):
                yield "agent", p

    @staticmethod
    def _read_meta(path: Path) -> dict | None:
        try:
            meta = json.loads(path.read_text())
            if not (isinstance(meta, dict) and ID_RE.fullmatch(str(meta.get("id", "")))):
                return None
            if "/" in meta["file"] or meta["file"].startswith("."):
                return None
            meta["t"] = epoch_ms(meta["created_at"])
            return meta
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def snapshot(self) -> tuple[dict, str]:
        """({"inbox": [...], "agent": [...]}, etag), each list newest first."""
        with self.lock:
            try:
                thumbs = set(os.listdir(self.thumbs))
            except OSError:
                thumbs = set()
            out: dict[str, list] = {"inbox": [], "agent": [], "feedback": [], "whiteboard": []}
            sig, seen = [], set()
            for section, path in self._meta_files():
                try:
                    mtime = path.stat().st_mtime_ns
                except OSError:
                    continue
                seen.add(path)
                cached = self._cache.get(path)
                if cached and cached[0] == mtime:
                    meta = cached[1]
                else:
                    meta = self._read_meta(path)
                    if meta is None:
                        continue
                    self._cache[path] = (mtime, meta)
                if not (path.parent / meta["file"]).is_file():
                    continue
                out[section].append(self._item(section, path, meta, thumbs))
                sig.append(f"{path}:{mtime}")
            for path in list(self._cache):
                if path not in seen:
                    del self._cache[path]
            for folder, mtimes, item in self._feedback_summaries():
                out["feedback"].append({**item, "thumb": f"/t/{item['id']}" if item["id"] in thumbs else None})
                sig.append(f"{folder}:{mtimes}")
            out["feedback"].sort(key=lambda i: (i["t"], i["n"]), reverse=True)
            for folder, mtimes, item in self._report_summaries():
                out["whiteboard"].append(item)
                sig.append(f"{folder}:{mtimes}")
            out["whiteboard"].sort(key=lambda i: i["t"], reverse=True)
            out["plans"] = []
            for folder, mtime, item in self.plans.summaries():
                out["plans"].append(item)
                sig.append(f"{folder}:{mtime}")
            out["plans"].sort(key=lambda i: (i["t"], i["n"]), reverse=True)
            # Ties: later labels first in the inbox, and a group's images in
            # the order they were pushed.
            out["inbox"].sort(key=lambda i: (i["t"], label_index(i.get("label", "A"))), reverse=True)
            out["agent"].sort(key=lambda i: (i["t"], -i.get("group_index", 0)), reverse=True)
            sig.sort()
            sig.append(",".join(sorted(thumbs)))
            etag = '"' + hashlib.sha1("\n".join(sig).encode()).hexdigest()[:20] + '"'
            return out, etag

    def _item(self, section: str, meta_path: Path, meta: dict, thumbs: set) -> dict:
        rel = meta_path.parent.relative_to(self.root) / meta["file"]
        item = dict(meta)
        item["section"] = section
        item["path"] = str(self.root / rel)
        item["src"] = "/f/" + quote(rel.as_posix()) + "?v=" + meta["id"]
        item["thumb"] = f"/t/{meta['id']}" if meta["id"] in thumbs else None
        return item

    def find(self, item_id: str) -> tuple[str, Path, dict] | None:
        with self.lock:
            self.snapshot()
            for path, (_, meta) in self._cache.items():
                if meta.get("id") == item_id:
                    section = "inbox" if path.parent == self.inbox else "agent"
                    return section, path, meta
            for folder, (_, item) in self._fcache.items():
                if item["id"] == item_id:
                    return "feedback", folder / "batch.json", item
        return None

    # the inbox

    def _next_label(self) -> int:
        try:
            return int((self.inbox / ".next").read_text())
        except (OSError, ValueError):
            used = [label_index(p.stem) for p in self.inbox.glob("*.json") if LABEL_RE.fullmatch(p.stem)]
            return max(used, default=-1) + 1

    def add_inbox(self, data: bytes, note: str = "") -> dict:
        ext = sniff(data)
        if not ext:
            raise UserError("not a PNG, JPEG, GIF or WebP image")
        w, h = image_size(data, ext)
        with self.lock:
            self.inbox.mkdir(parents=True, exist_ok=True)
            n = self._next_label()
            label = label_for(n)
            for old in self.inbox.glob(f"{label}.*"):
                old.unlink()
            meta = {
                "id": new_id(),
                "label": label,
                "created_at": now_iso(),
                "file": f"{label}.{ext}",
                "note": note.strip()[:MAX_NOTE],
                "width": w,
                "height": h,
                "bytes": len(data),
            }
            write_atomic(self.inbox / meta["file"], data)
            write_json(self.inbox / f"{label}.json", meta)
            (self.inbox / ".next").write_text(str(n + 1))
            meta["t"] = epoch_ms(meta["created_at"])
            return self._item("inbox", self.inbox / f"{label}.json", meta, set())

    def set_note(self, item_id: str, note: str) -> None:
        with self.lock:
            found = self.find(item_id)
            if not found or found[0] != "inbox":
                raise KeyError(item_id)
            _, path, meta = found
            meta = {k: v for k, v in meta.items() if k != "t"}
            meta["note"] = note.strip()[:MAX_NOTE]
            write_json(path, meta)

    def clear_inbox(self) -> int:
        """Move the inbox to archive/<stamp>/ and start the labels again at A."""
        with self.lock:
            if not self.inbox.is_dir():
                return 0
            files = [p for p in self.inbox.iterdir() if p.name != ".next" and not p.name.startswith(".")]
            metas = [p for p in files if p.suffix == ".json"]
            for p in metas:
                meta = self._read_meta(p)
                if meta:
                    (self.thumbs / meta["id"]).unlink(missing_ok=True)
            if files:
                dest = self.archive / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
                dest.mkdir(parents=True)
                for p in files:
                    shutil.move(str(p), str(dest / p.name))
            (self.inbox / ".next").unlink(missing_ok=True)
            return len(metas)

    # agent screenshots

    def add_agent(self, images: list[tuple[str, bytes, str]], fields: dict) -> list[dict]:
        """Store images (source name, bytes, ext) under one push; fields holds
        kind, title, description, url, tags, ref, project, worktree, branch,
        cwd and agent."""
        folder = self.agent / path_part(fields["project"]) / path_part(fields["worktree"] or "_")
        folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        created = now_iso()
        group = new_id() if len(images) > 1 else ""
        base = f"{stamp}-{fields['kind']}-{slugify(fields['title'])}"
        items = []
        for i, (source, data, ext) in enumerate(images):
            stem = base + (f"-{i + 1}" if len(images) > 1 else "")
            name, n = stem, 1
            while True:
                # Reserve the name: two agents pushing in the same second with
                # the same title must not overwrite each other.
                try:
                    with open(folder / f"{name}.json", "x"):
                        break
                except FileExistsError:
                    n += 1
                    name = f"{stem}-{n}"
            w, h = image_size(data, ext)
            meta = {
                "id": new_id(),
                "kind": fields["kind"],
                "title": fields["title"],
                "description": fields.get("description", ""),
                "url": fields.get("url", ""),
                "tags": fields.get("tags", []),
                "ref": fields.get("ref", ""),
                "project": fields["project"],
                "worktree": fields["worktree"],
                "branch": fields.get("branch", ""),
                "cwd": fields.get("cwd", ""),
                "agent": fields.get("agent", ""),
                "created_at": created,
                "file": f"{name}.{ext}",
                "source_name": source,
                "width": w,
                "height": h,
                "bytes": len(data),
                "group": group,
                "group_index": i,
                "group_size": len(images),
            }
            write_atomic(folder / meta["file"], data)
            write_json(folder / f"{name}.json", meta)
            meta["t"] = epoch_ms(created)
            items.append(self._item("agent", folder / f"{name}.json", meta, set()))
        return items

    # feedback from the browser overlay

    def _next_feedback(self) -> int:
        try:
            return int((self.feedback / ".next").read_text())
        except (OSError, ValueError):
            used = [int(m[1]) for m in map(FEEDBACK_RE.fullmatch, self._feedback_names()) if m]
            return max(used, default=0) + 1

    def _feedback_names(self) -> list[str]:
        try:
            return [p.name for p in self.feedback.iterdir() if FEEDBACK_RE.fullmatch(p.name)]
        except OSError:
            return []

    def add_feedback(self, batch: dict, origin: str = "") -> dict:
        """Store one batch from annotate.js as the next F<n>. Its screenshot,
        if any, comes as a data: URL in batch["screenshot"]."""
        if not isinstance(batch, dict):
            raise UserError("expected a JSON object")
        shot = batch.pop("screenshot", None) or ""
        data, ext = b"", ""
        if shot:
            m = re.fullmatch(r"data:image/[a-z]+;base64,([A-Za-z0-9+/=\s]+)", str(shot))
            try:
                data = base64.b64decode(m[1]) if m else b""
            except (binascii.Error, ValueError):
                data = b""
            ext = sniff(data) or ""
            if not ext:
                raise UserError("the screenshot is not a PNG, JPEG, GIF or WebP data: URL")
        meta = clamp(batch)
        if not isinstance(meta.get("pins"), list):
            meta["pins"] = []
        if not isinstance(meta.get("shapes"), list):
            meta["shapes"] = []
        if not (meta["pins"] or meta["shapes"] or meta.get("note")):
            raise UserError("nothing to send: no pins, drawings or note")
        if not loopback_origin(origin):
            url = urlsplit(str(meta.get("url") or ""))
            origin = f"{url.scheme}://{url.netloc}" if url.scheme and url.netloc else ""
        try:
            port = urlsplit(origin).port or {"http": 80, "https": 443}.get(urlsplit(origin).scheme)
        except ValueError:
            port = None
        w, h = image_size(data, ext) if data else (0, 0)
        with self.lock:
            self.feedback.mkdir(parents=True, exist_ok=True)
            n = self._next_feedback()
            label = f"F{n}"
            folder = self.feedback / label
            if folder.exists():
                shutil.rmtree(folder)
            folder.mkdir()
            meta.update({
                "id": new_id(),
                "label": label,
                "created_at": now_iso(),
                "origin": origin,
                "port": port,
                "file": f"screenshot.{ext}" if data else "",
                "width": w,
                "height": h,
                "bytes": len(data),
            })
            if data:
                write_atomic(folder / meta["file"], data)
            write_json(folder / "batch.json", meta)
            (self.feedback / ".next").write_text(str(n + 1))
            return self._feedback_summary(folder, meta, {})

    def read_feedback(self, folder: Path) -> tuple[dict, dict]:
        """(batch, status) of feedback/F<n>/; raises OSError or ValueError."""
        meta = json.loads((folder / "batch.json").read_text())
        if not (isinstance(meta, dict) and ID_RE.fullmatch(str(meta.get("id", "")))):
            raise ValueError(f"{folder / 'batch.json'} is not a feedback batch")
        if not isinstance(meta.get("pins"), list):
            meta["pins"] = []
        try:
            status = json.loads((folder / "status.json").read_text())
        except (OSError, ValueError):
            status = {}
        if not isinstance(status, dict) or not isinstance(status.get("pins"), dict):
            status = {"pins": {}}
        return meta, status

    def _feedback_summaries(self):
        """(folder, mtimes, summary) per batch, cached by mtime."""
        seen = set()
        for name in self._feedback_names():
            folder = self.feedback / name
            try:
                mtimes = (folder.joinpath("batch.json").stat().st_mtime_ns, 0)
            except OSError:
                continue
            try:
                mtimes = (mtimes[0], folder.joinpath("status.json").stat().st_mtime_ns)
            except OSError:
                pass
            seen.add(folder)
            cached = self._fcache.get(folder)
            if not cached or cached[0] != mtimes:
                try:
                    meta, status = self.read_feedback(folder)
                    cached = (mtimes, self._feedback_summary(folder, meta, status))
                except (OSError, ValueError, KeyError, TypeError, AttributeError):
                    continue
                self._fcache[folder] = cached
            yield folder, mtimes, cached[1]
        for folder in list(self._fcache):
            if folder not in seen:
                del self._fcache[folder]

    def _feedback_summary(self, folder: Path, meta: dict, status: dict) -> dict:
        """What the web page and the overlay need: no HTML or styles."""
        states = status.get("pins", {}) if isinstance(status.get("pins"), dict) else {}
        batch_url = str(meta.get("url") or "")
        pins = []
        for i, pin in enumerate(meta.get("pins") or []):
            if not isinstance(pin, dict):
                continue
            n = pin_number(pin, i)
            st = states.get(str(n)) if isinstance(states.get(str(n)), dict) else {}
            pins.append({
                "n": n,
                "note": str(pin.get("note") or ""),
                "source": source_text(pin.get("source")),
                "selector": str(pin.get("selector") or ""),
                "point": pin.get("point") if isinstance(pin.get("point"), dict) else None,
                "rect": pin.get("rect") if isinstance(pin.get("rect"), dict) else None,
                # The page the pin was made on, so its reply shows there.
                "route": item_route(pin, batch_url) or "",
                "status": st.get("status") if st.get("status") in PIN_STATUSES else "open",
                "reply": str(st.get("reply") or ""),
                "thread": pin_thread(st),
            })
        ctx = meta.get("context") if isinstance(meta.get("context"), dict) else {}
        capture = meta.get("capture") if isinstance(meta.get("capture"), dict) else {}
        file = str(meta.get("file") or "")
        rel = folder.relative_to(self.root)
        return {
            "id": meta["id"],
            "label": meta["label"],
            "n": int(meta["label"][1:]) if FEEDBACK_RE.fullmatch(str(meta["label"])) else 0,
            "section": "feedback",
            "created_at": meta["created_at"],
            "t": epoch_ms(meta["created_at"]),
            "path": str(folder),
            "file": file,
            "src": "/f/" + quote((rel / file).as_posix()) + "?v=" + meta["id"] if file else None,
            "thumb": None,
            "width": meta.get("width") or 0,
            "height": meta.get("height") or 0,
            "url": str(meta.get("url") or ""),
            "title": str(meta.get("title") or ""),
            "origin": str(meta.get("origin") or ""),
            "port": meta.get("port"),
            "project": str(ctx.get("project") or ""),
            "worktree": str(ctx.get("worktree") or ""),
            "branch": str(ctx.get("branch") or ""),
            "toplevel": str(ctx.get("toplevel") or ""),
            "root": str(ctx.get("root") or ""),
            "note": str(meta.get("note") or ""),
            "capture": str(capture.get("method") or "none"),
            "viewport": meta.get("viewport") if isinstance(meta.get("viewport"), dict) else {},
            "scroll": meta.get("scroll") if isinstance(meta.get("scroll"), dict) else {},
            "pins": pins,
            "shapes": len(meta.get("shapes") or []),
        }

    def feedback_folder(self, ref: str, here: Path | None = None) -> Path:
        """feedback/F<n>/ for "F3", "3", "feedback F3", "latest", or a path
        to a batch's folder or batch.json. With `here`, "latest" is the newest
        batch from that checkout, or the newest of all when it has none."""
        p = Path(ref).expanduser()
        if "/" in ref and p.name == "batch.json":
            p = p.parent
        if "/" in ref:
            if (p / "batch.json").is_file():
                return p
            raise UserError(f"no feedback batch at {ref}")
        key = re.sub(r"(?i)^\s*feedback\s*", "", ref).strip().upper()
        names = sorted(self._feedback_names(), key=lambda n: int(n[1:]))
        if is_latest(ref) and names:
            with self.lock:
                items = sorted((i for _, _, i in self._feedback_summaries()), key=lambda i: (i["t"], i["n"]))
            mine = [i for i in items if here and same_checkout(i, here)]
            if mine or items:
                return Path((mine or items)[-1]["path"])
        key = key if key.startswith("F") else "F" + key
        if key in names and (self.feedback / key / "batch.json").is_file():
            return self.feedback / key
        have = ", ".join(names) or "none yet"
        raise UserError(f"no feedback {ref.strip()} (current: {have})")

    @staticmethod
    @contextlib.contextmanager
    def _batch_gone(folder: Path):
        """A batch cleared or deleted while a pin was being updated: say so
        (a UserError, so the CLI prints one line and the server answers 400)
        instead of a FileNotFoundError traceback. Any other missing file is
        still an error."""
        try:
            yield
        except FileNotFoundError as e:
            if (folder / "batch.json").is_file():
                raise
            raise UserError(f"feedback {folder.name} was cleared or deleted: it is no longer in the inbox") from e

    def set_pin(self, folder: Path, n: int, status: str | None, reply: str | None) -> dict:
        """Record the agent's status and reply for pin n; returns its entry.
        Declining needs a reason, which the user sees next to the pin."""
        if status is not None and status not in PIN_STATUSES:
            raise UserError(f"the status is one of {', '.join(PIN_STATUSES)}")
        if status == "declined" and not (reply or "").strip():
            raise UserError(f"declining pin {n} needs a reason: --reply \"why you won't change it\"")
        with self._batch_gone(folder), feedback_lock(folder), self.lock:
            # Read inside the lock, so an answer written meanwhile is kept.
            meta, current = self.read_feedback(folder)
            numbers = [pin_number(p, i) for i, p in enumerate(meta["pins"]) if isinstance(p, dict)]
            if n not in numbers:
                have = ", ".join(map(str, numbers)) or "none"
                raise UserError(f"{meta['label']} has no pin {n} (pins: {have})")
            entry = dict(current["pins"].get(str(n)) or {})
            if status:
                if status != entry.get("status", "open") and reply is None:
                    # The last reply was about the old state (a reason to
                    # decline, a question): drop it, keeping it in the thread.
                    entry["thread"] = pin_thread(entry)
                    entry.pop("reply", None)
                entry["status"] = status
            if reply is not None:
                reply = reply.strip()[:MAX_REPLY]
                if reply:
                    entry["thread"] = [*pin_thread(entry), {"from": "agent", "text": reply, "at": now_iso()}]
                entry["reply"] = reply
            entry["updated_at"] = now_iso()
            current["pins"][str(n)] = entry
            write_json(folder / "status.json", current)
            return entry

    def answer_pin(self, folder: Path, n: int, text: str) -> dict:
        """Record the user's answer to the agent about pin n (to a question,
        "not fixed" on a done pin, or why a declined pin should be done after
        all) and open the pin again. The thread keeps what came before."""
        text = text.strip()[:MAX_REPLY]
        if not text:
            raise UserError("the answer is empty")
        with self._batch_gone(folder), feedback_lock(folder), self.lock:
            meta, current = self.read_feedback(folder)
            numbers = [pin_number(p, i) for i, p in enumerate(meta["pins"]) if isinstance(p, dict)]
            if n not in numbers:
                raise UserError(f"{meta['label']} has no pin {n}")
            entry = dict(current["pins"].get(str(n)) or {})
            entry["thread"] = [*pin_thread(entry), {"from": "user", "text": text, "at": now_iso()}]
            entry["status"] = "open"
            entry["updated_at"] = now_iso()
            current["pins"][str(n)] = entry
            write_json(folder / "status.json", current)
            return entry

    def feedback_by_id(self, item_id: str) -> dict | None:
        return next((i for i in self.snapshot()[0]["feedback"] if i["id"] == item_id), None)

    def clear_feedback(self) -> int:
        """Move every batch to archive/<stamp>/feedback/ and start again at F1."""
        with self.lock:
            names = self._feedback_names()
            for name in names:
                try:
                    item_id = json.loads((self.feedback / name / "batch.json").read_text())["id"]
                    (self.thumbs / str(item_id)).unlink(missing_ok=True)
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            if names:
                dest = self.archive / datetime.now().strftime("%Y%m%d-%H%M%S-%f") / "feedback"
                dest.mkdir(parents=True)
                for name in names:
                    shutil.move(str(self.feedback / name), str(dest / name))
            (self.feedback / ".next").unlink(missing_ok=True)
            self._fcache.clear()
            return len(names)

    # whiteboard reports

    def _report_ids(self) -> list[str]:
        if not self.whiteboards:
            return []
        return [
            f"{p.parent.parent.name}/{p.parent.name}" for p in self.whiteboards.glob("*/*/index.html")
            if REPORT_PART_RE.fullmatch(p.parent.name) and REPORT_PART_RE.fullmatch(p.parent.parent.name)
        ]

    def _report_summaries(self):
        """(folder, mtimes, summary) per report, cached by mtime."""
        seen = set()
        for rid in self._report_ids():
            folder = self.whiteboards / rid
            mtimes = tuple(_mtime(folder / f) for f in ("index.html", "spec.json", "hunks.json", "questions.json", "screenshot.png"))
            seen.add(folder)
            cached = self._wcache.get(folder)
            if not cached or cached[0] != mtimes:
                cached = self._wcache[folder] = (mtimes, report_summary(folder, rid))
            yield folder, mtimes, cached[1]
        for folder in list(self._wcache):
            if folder not in seen:
                del self._wcache[folder]

    def report_by_id(self, report_id: str) -> Path | None:
        """The folder of report "<repo>/<report>" in the whiteboard
        directory; never a path elsewhere, since the page names it."""
        parts = report_id.split("/")
        if not self.whiteboards or len(parts) != 2 or not all(REPORT_PART_RE.fullmatch(x) for x in parts):
            return None
        folder = self.whiteboards / parts[0] / parts[1]
        return folder if (folder / "index.html").is_file() else None

    def report_folder(self, ref: str) -> Path:
        """A report's folder, for the CLI: "<repo>/<report>", or a path to
        the folder or to a file in it."""
        p = Path(ref).expanduser()
        if p.is_file():
            p = p.parent
        if (p / "index.html").is_file() and (p / "hunks.json").is_file():
            return p.resolve()
        folder = self.report_by_id(ref.strip("/"))
        if folder:
            return folder
        raise UserError(f"no whiteboard report at {ref}")

    # either

    def delete(self, item_id: str) -> bool:
        with self.lock:
            found = self.find(item_id)
            if not found:
                return False
            section, path, meta = found
            if section == "feedback":
                shutil.rmtree(path.parent, ignore_errors=True)
                self._fcache.pop(path.parent, None)
                (self.thumbs / item_id).unlink(missing_ok=True)
                return True
            (path.parent / meta["file"]).unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            (self.thumbs / item_id).unlink(missing_ok=True)
            self._cache.pop(path, None)
            return True

    def save_thumb(self, item_id: str, data: bytes) -> None:
        if not sniff(data):
            raise UserError("thumbnail is not an image")
        if not self.find(item_id):
            raise KeyError(item_id)
        self.thumbs.mkdir(exist_ok=True)
        write_atomic(self.thumbs / item_id, data)

    def prune(self, older_than: float, dry_run: bool = False) -> tuple[list[dict], list[Path]]:
        """Delete agent screenshots and archived inboxes older than
        older_than seconds. The current inbox is left alone."""
        cutoff = time.time() - older_than
        with self.lock:
            data, _ = self.snapshot()
            old = [i for i in data["agent"] if i["t"] / 1000 < cutoff]
            archives = []
            if self.archive.is_dir():
                archives = [p for p in self.archive.iterdir() if p.is_dir() and p.stat().st_mtime < cutoff]
            if not dry_run:
                for item in old:
                    self.delete(item["id"])
                for p in archives:
                    shutil.rmtree(p, ignore_errors=True)
                if self.agent.is_dir():
                    for d in sorted(self.agent.glob("*/*"), reverse=True) + sorted(self.agent.glob("*")):
                        if d.is_dir() and not any(d.iterdir()):
                            d.rmdir()
            return old, archives


# ------------------------------------------------------------------ server


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def make_handler(store: Store, bind_host: str, port: int, deliver=None):
    """deliver(item) hands a new feedback batch to its agent (see
    deliver_feedback); None leaves it to the user to paste the prompt."""
    # The bind address is the operator's own, so short forms such as 127.1 count too.
    check_host = loopback_host(bind_host) or bind_host.startswith("127.")
    hostname = socket.gethostname()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "screenshot-inbox"
        sys_version = ""

        # The Origin to allow on this response, set per request by _route.
        _cors: str | None = None

        def log_message(self, *args):
            pass

        # plumbing

        def _host_ok(self) -> bool:
            if not check_host:
                return True
            host = self.headers.get("Host", "")
            name = host[1 : host.find("]")] if host.startswith("[") else host.rsplit(":", 1)[0]
            return loopback_host(name)

        def _send(self, status: int, body: bytes, ctype: str, headers: dict | None = None):
            if (
                len(body) > 1024
                and ctype.startswith(("text/", "application/json"))
                and "gzip" in self.headers.get("Accept-Encoding", "")
            ):
                body = gzip.compress(body, 5)
                headers = {**(headers or {}), "Content-Encoding": "gzip", "Vary": "Accept-Encoding"}
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if self._cors:
                self.send_header("Access-Control-Allow-Origin", self._cors)
                self.send_header("Vary", "Origin")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            if status >= 400:
                # The request body may be unread; do not reuse the connection.
                self.close_connection = True
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: int, obj, headers: dict | None = None):
            body = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode()
            self._send(status, body, "application/json", {"Cache-Control": "no-store", **(headers or {})})

        def _error(self, status: int, message: str):
            self._json(status, {"error": message})

        def _body(self, limit: int) -> bytes:
            length = self.headers.get("Content-Length")
            if length is None or not length.isdigit():
                raise _HTTPError(411, "Content-Length required")
            if int(length) > limit:
                raise _HTTPError(413, f"larger than {limit // (1024 * 1024)} MB")
            return self.rfile.read(int(length))

        # routing

        def do_GET(self):
            self._route("GET")

        def do_HEAD(self):
            self._route("GET")

        def do_POST(self):
            self._route("POST")

        def do_DELETE(self):
            self._route("DELETE")

        def do_OPTIONS(self):
            self._route("OPTIONS")

        def _cors_origin(self, path: str) -> str | None:
            """The annotate.js overlay runs in the app, on another localhost
            port, and calls CORS_PATHS from there. Those paths, and only they,
            allow pages on loopback origins; other sites get no CORS grant, so
            they still cannot add the write header."""
            origin = self.headers.get("Origin", "")
            return origin if path in CORS_PATHS and loopback_origin(origin) else None

        def _preflight(self, path: str):
            if not self._cors:
                return self._error(403, "cross-origin requests are not allowed here")
            headers = {
                "Access-Control-Allow-Methods": "GET, POST",
                "Access-Control-Allow-Headers": f"Content-Type, {WRITE_HEADER}",
                "Access-Control-Max-Age": "600",
            }
            if self.headers.get("Access-Control-Request-Private-Network") == "true":
                headers["Access-Control-Allow-Private-Network"] = "true"
            self._send(204, b"", "text/plain", headers)

        def _route(self, method: str):
            self._cors = None
            if not self._host_ok():
                return self._error(403, "unexpected Host header")
            path = urlsplit(self.path).path
            self._cors = self._cors_origin(path)
            if method == "OPTIONS":
                return self._preflight(path)
            if method != "GET" and self.headers.get(WRITE_HEADER) != "1":
                return self._error(403, f"missing {WRITE_HEADER} header")
            try:
                if method == "GET":
                    self._get(path)
                elif method == "POST":
                    self._post(path)
                else:
                    self._delete(path)
            except _HTTPError as e:
                self._error(e.status, e.message)
            except UserError as e:
                self._error(400, str(e))
            except KeyError:
                self._error(404, "no such screenshot")

        def _get(self, path: str):
            if path in ("/", "/index.html"):
                data, etag = store.snapshot()
                boot = {"items": data, "etag": etag, "root": str(store.root), "whiteboards": str(store.whiteboards or ""), "host": hostname, "port": port}
                body = read_page("inbox").replace("null/*__BOOT__*/", json.dumps(boot, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/"))
                return self._send(
                    200,
                    body.encode(),
                    "text/html; charset=utf-8",
                    {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
                )
            if path == "/api/items":
                data, etag = store.snapshot()
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.end_headers()
                    return
                return self._json(200, data, {"ETag": etag, "Cache-Control": "no-cache"})
            if path == "/api/ping":
                return self._json(200, {"app": "screenshot-inbox"})
            if path == "/annotate.js":
                return self._static(ANNOTATE_JS, "text/javascript; charset=utf-8")
            if path.startswith("/web/"):
                name = path[5:]
                if name not in WEB_FILES:
                    raise _HTTPError(404, "not found")
                return self._static(util.WEB / name, WEB_FILES[name])
            if path == "/api/feedback/status":
                return self._feedback_status()
            if path.startswith("/f/"):
                return self._file(unquote(path[3:]))
            if path.startswith("/t/"):
                return self._thumb(path[3:])
            if path.startswith("/wb/"):
                return self._report_file(path[4:])
            if path == "/api/wb/questions":
                folder = self._report(parse_qs(urlsplit(self.path).query).get("report", [""])[0])
                return self._json(200, {"questions": read_questions(folder)})
            if path == "/api/wb/reviews":
                folder = self._report(parse_qs(urlsplit(self.path).query).get("report", [""])[0])
                return self._json(200, {"reviews": read_reviews(folder)})
            if path == "/plan" or path.startswith(("/plan/", "/api/plans/")):
                return plans_get(self, path, store.plans)
            raise _HTTPError(404, "not found")

        def _report(self, report_id: str) -> Path:
            folder = store.report_by_id(report_id)
            if not folder:
                raise _HTTPError(404, "no such whiteboard report")
            return folder

        def _report_file(self, rest: str):
            """/wb/<repo>/<report>/ serves the report's page, and a few of
            its files next to it."""
            parts = [unquote(x) for x in rest.split("/")]
            if len(parts) == 2:
                self.send_response(301)
                self.send_header("Location", self.path.split("?")[0] + "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if len(parts) != 3 or (parts[2] or "index.html") not in REPORT_FILES:
                raise _HTTPError(404, "not found")
            name = parts[2] or "index.html"
            target = self._report(f"{parts[0]}/{parts[1]}") / name
            if not target.is_file():
                raise _HTTPError(404, "not found")
            self._send(200, target.read_bytes(), REPORT_FILES[name], {"Cache-Control": "no-cache", "Referrer-Policy": "no-referrer"})

        def _static(self, target: Path, ctype: str):
            """A file of the app, revalidated on every load by its mtime."""
            try:
                st = target.stat()
            except OSError:
                raise _HTTPError(404, f"{target} is missing")
            etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.end_headers()
                return
            self._send(200, target.read_bytes(), ctype, {"ETag": etag, "Cache-Control": "no-cache"})

        def _feedback_status(self):
            """The batches this page's origin sent, newest first, with the
            agent's status and reply per pin, for the overlay to show. Two
            apps run on one port at different times share an origin, so with
            ?root= (the page's absolute Vite root) a batch that has a root
            must match it; names such as the worktree collide ("main"). When
            either side has no root, the origin alone decides (the overlay
            then matches the path)."""
            origin = self.headers.get("Origin") or ""
            root = parse_qs(urlsplit(self.path).query).get("root", [None])[0]
            items = [
                i for i in store.snapshot()[0]["feedback"]
                if i["origin"] == origin and (not root or not i["root"] or i["root"] == root)
            ][:20]
            keep = ("label", "id", "created_at", "url", "pins")
            self._json(200, {"batches": [{k: i[k] for k in keep} for i in items]})

        def _file(self, rel: str):
            root = store.root.resolve()
            target = (root / rel).resolve()
            ext = target.suffix[1:].lower()
            if root not in target.parents or ext not in TYPES or not target.is_file():
                raise _HTTPError(404, "not found")
            self._stream(target, TYPES[ext])

        def _thumb(self, item_id: str):
            target = store.thumbs / item_id
            if not ID_RE.fullmatch(item_id) or not target.is_file():
                raise _HTTPError(404, "not found")
            with open(target, "rb") as f:
                ext = sniff(f.read(16)) or "png"
            self._stream(target, TYPES[ext])

        def _stream(self, target: Path, ctype: str):
            size = target.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(size))
            # Every URL carries the item's id, so its bytes never change.
            self.send_header("Cache-Control", "private, max-age=31536000, immutable")
            self.end_headers()
            if self.command != "HEAD":
                with open(target, "rb") as f:
                    shutil.copyfileobj(f, self.wfile, 256 * 1024)

        def _post(self, path: str):
            if path == "/api/feedback":
                try:
                    batch = json.loads(self._body(MAX_FEEDBACK), parse_constant=lambda c: None)
                except ValueError:
                    raise _HTTPError(400, "expected a JSON body")
                item = store.add_feedback(batch, self.headers.get("Origin") or "")
                out = {**item, "prompt": feedback_prompt(item)}
                # The overlay sends ?deliver=0 when the user turned it off.
                if deliver and parse_qs(urlsplit(self.path).query).get("deliver") != ["0"]:
                    out["delivery"] = d = deliver(item)
                    print(f"  {item['label']} " + (f"handed to the agent in {d['worktree']}" if d["sent"] else f"not handed to an agent: {d['reason']}"), flush=True)
                return self._json(201, out)
            if path == "/api/feedback/answer":
                try:
                    body = json.loads(self._body(64 * 1024))
                    item_id, n, text = str(body["id"]), int(body["pin"]), str(body["text"])
                except (ValueError, KeyError, TypeError):
                    raise _HTTPError(400, 'expected JSON {"id": ..., "pin": N, "text": ...}')
                item = store.feedback_by_id(item_id)
                if not item:
                    raise _HTTPError(404, "no such feedback batch")
                # A page answers only for its own batches.
                origin = self.headers.get("Origin")
                if origin and origin != item["origin"]:
                    raise _HTTPError(403, "that batch came from another page")
                entry = store.answer_pin(Path(item["path"]), n, text)
                out = {"label": item["label"], "pin": n, "entry": entry, "prompt": answer_prompt(item, n)}
                if deliver and parse_qs(urlsplit(self.path).query).get("deliver") != ["0"]:
                    out["delivery"] = d = deliver(item, prompt=out["prompt"])
                    print(f"  {item['label']}.{n} answer " + (f"handed to the agent in {d['worktree']}" if d["sent"] else f"not handed to an agent: {d['reason']}"), flush=True)
                return self._json(200, out)
            if path == "/api/wb/ask":
                # Same origin only: not in CORS_PATHS, so no other page can
                # add the write header.
                try:
                    body = json.loads(self._body(64 * 1024))
                    report, text, n = str(body["report"]), str(body["text"]), body.get("n")
                    if n is not None and type(n) is not int:
                        raise TypeError
                except (ValueError, KeyError, TypeError):
                    raise _HTTPError(400, 'expected JSON {"report": ..., "text": ..., "n": N or "target": ...}')
                folder = self._report(report)
                q = add_message(folder, "user", text, n, str(body.get("target") or ""),
                                str(body.get("title") or ""), str(body.get("context") or ""))
                out = {"question": q, "prompt": question_prompt(folder, q["n"], follow_up=n is not None)}
                if deliver:
                    out["delivery"] = d = deliver({"toplevel": report_meta(folder).get("repo") or ""}, prompt=out["prompt"])
                    print(f"  {report} {q['label']} " + (f"handed to the agent in {d['worktree']}" if d["sent"] else f"not handed to an agent: {d['reason']}"), flush=True)
                return self._json(201 if n is None else 200, out)
            if path == "/api/wb/review":
                # Same origin only, as /api/wb/ask.
                try:
                    body = json.loads(self._body(1024 * 1024))
                    folder = self._report(str(body["report"]))
                except (ValueError, KeyError, TypeError):
                    raise _HTTPError(400, 'expected JSON {"report": ..., "comments": [...]} or {"report": ..., "r": N, "c": M, "text": ...}')
                code, out = post_review(folder, body)
                if deliver:
                    out["delivery"] = d = deliver({"toplevel": report_meta(folder).get("repo") or ""}, prompt=out["prompt"])
                    print(f"  {body['report']} {out['review']['label']} " + (f"handed to the agent in {d['worktree']}" if d["sent"] else f"not handed to an agent: {d['reason']}"), flush=True)
                return self._json(code, out)
            if path.startswith("/api/plans/"):
                return plans_post(self, path, store.plans, deliver)
            if path == "/api/feedback/clear":
                return self._json(200, {"cleared": store.clear_feedback()})
            if path == "/api/inbox":
                note = unquote(self.headers.get("X-Note", ""))
                return self._json(201, store.add_inbox(self._body(MAX_IMAGE), note))
            if path == "/api/inbox/clear":
                return self._json(200, {"cleared": store.clear_inbox()})
            m = re.fullmatch(r"/api/thumb/([0-9a-f]{12})", path)
            if m:
                store.save_thumb(m[1], self._body(MAX_THUMB))
                return self._json(200, {"thumb": f"/t/{m[1]}"})
            m = re.fullmatch(r"/api/item/([0-9a-f]{12})/note", path)
            if m:
                try:
                    note = json.loads(self._body(64 * 1024) or b"{}").get("note", "")
                except (ValueError, AttributeError):
                    raise _HTTPError(400, "expected JSON {\"note\": ...}")
                store.set_note(m[1], str(note))
                return self._json(200, {"ok": True})
            raise _HTTPError(404, "not found")

        def _delete(self, path: str):
            m = re.fullmatch(r"/api/item/([0-9a-f]{12})", path)
            if not m or not store.delete(m[1]):
                raise _HTTPError(404, "no such screenshot")
            self._json(200, {"ok": True})

    return Handler


# ---------------------------------------------------------------- commands


def cmd_serve(args) -> None:
    check_pages()
    store = Store(ensure_root(data_dir()), whiteboard_dir())
    port = args.port if args.port is not None else default_port()
    Server.address_family = socket.AF_INET6 if ":" in args.host else socket.AF_INET
    try:
        server = Server((args.host, port), make_handler(store, args.host, port, None if args.no_deliver else deliver_feedback))
    except OSError as e:
        if e.errno == errno.EADDRINUSE:
            if server_running(port):
                raise UserError(f"port {port} is taken (already running? open http://localhost:{port}); pick another with --port") from e
            raise UserError(f"port {port} is in use; pick another with --port") from e
        raise UserError(f"cannot listen on {args.host}:{port}: {e.strerror}") from e
    shown = "localhost" if args.host in LOOPBACK or args.host.startswith("127.") else args.host
    print("Screenshot Inbox", flush=True)
    print(f"  open    http://{shown}:{port}")
    print(f"  data    {store.root}")
    if shown == "localhost":
        print(f"  tunnel  ssh -N -L {port}:127.0.0.1:{port} {socket.gethostname()}   (from your laptop)")
    print("  stop    Ctrl-C", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def cmd_push(args) -> None:
    title = " ".join(args.title.split())
    if not title:
        raise UserError("--title is empty")
    if len(title) > MAX_TITLE:
        raise UserError(f"--title is {len(title)} characters; keep it to {MAX_TITLE} or fewer")
    images = []
    for name in args.images:
        p = Path(name)
        try:
            data = p.read_bytes()
        except OSError as e:
            raise UserError(f"{name}: {e.strerror}") from e
        if len(data) > MAX_IMAGE:
            raise UserError(f"{name}: larger than {MAX_IMAGE // (1024 * 1024)} MB")
        ext = sniff(data)
        if not ext:
            raise UserError(f"{name}: not a PNG, JPEG, GIF or WebP image")
        images.append((p.name, data, ext))
    cwd = Path.cwd()
    ctx = git_context(cwd)
    project = args.project or ctx.get("project") or cwd.name or "unknown"
    worktree = args.worktree if args.worktree is not None else ctx.get("worktree", "")
    store = Store(ensure_root(data_dir()))
    items = store.add_agent(
        images,
        {
            "kind": args.kind,
            "title": title,
            "description": (args.desc or "").strip(),
            "url": (args.url or "").strip(),
            "tags": [t.strip() for t in (args.tags or "").split(",") if t.strip()],
            "ref": (args.ref or "").strip().upper().removeprefix("SCREENSHOT").strip(),
            "project": project,
            "worktree": worktree,
            "branch": ctx.get("branch", ""),
            "cwd": str(cwd),
            "agent": args.agent if args.agent is not None else detect_agent(),
        },
    )
    port = default_port()
    link = f"http://localhost:{port}/#a/{items[0]['id']}"
    if args.json:
        print(json.dumps({"link": link, "items": items}, indent=2, ensure_ascii=False))
        return
    where = project + (f" › {worktree}" if worktree else "")
    plural = "s" if len(items) > 1 else ""
    print(f"Pushed {len(items)} {args.kind} screenshot{plural} · {where}")
    for item in items:
        print(f"  {item['path']}")
    print(f"  view: {link}")
    if not server_running(port):
        print("  (the viewer is not running; start it with: screenshot-inbox)")


def _match_label(text: str) -> str:
    return re.sub(r"(?i)^\s*screenshot\s*", "", text).strip().upper()


def cmd_path(args) -> None:
    store = Store(data_dir())
    inbox = store.snapshot()[0]["inbox"]
    by_label = {i["label"]: i for i in inbox}
    missing = []
    for raw in args.labels:
        label = _match_label(raw)
        if label in ("LATEST", "LAST", "NEWEST") and inbox:
            print(inbox[0]["path"])
        elif label in by_label:
            print(by_label[label]["path"])
        else:
            missing.append(raw)
    if missing:
        have = ", ".join(sorted(by_label, key=label_index)) or "none; the inbox is empty"
        raise UserError(f"no inbox screenshot {', '.join(missing)} (current: {have})")


def cmd_list(args) -> None:
    store = Store(data_dir())
    data = store.snapshot()[0]
    now = time.time()
    if args.inbox:
        items = data["inbox"]
        if args.json:
            print(json.dumps(items, indent=2, ensure_ascii=False))
            return
        if not items:
            print("The inbox is empty.")
            return
        for i in items:
            size = f"{i['width']}×{i['height']}" if i.get("width") else ""
            note = f"  “{i['note']}”" if i.get("note") else ""
            print(f"{i['label']:<3} {ago(now - i['t'] / 1000):<9} {size:<10} {i['path']}{note}")
        return
    items = data["agent"]
    if args.since:
        cutoff = (now - parse_duration(args.since)) * 1000
        items = [i for i in items if i["t"] >= cutoff]
    if args.project:
        items = [i for i in items if i["project"] == args.project]
    if args.worktree:
        items = [i for i in items if i["worktree"] == args.worktree]
    items = items[: args.limit] if args.limit else items
    if args.json:
        print(json.dumps(items, indent=2, ensure_ascii=False))
        return
    if not items:
        print("No agent screenshots.")
        return
    for i in items:
        where = i["project"] + (f" › {i['worktree']}" if i["worktree"] else "")
        print(f"{ago(now - i['t'] / 1000):<9} {i['kind'].upper():<4}  {where}  {i['title']}\n          {i['path']}")


# ---------------------------------------------------------------- feedback


def feedback_prompt(item: dict) -> str:
    """What the overlay and the page copy for the user to paste to the agent."""
    return f"Use the screenshot-inbox skill and address feedback {item['label']} ({item['path']})"


def answer_prompt(item: dict, n: int) -> str:
    """What reaches the agent when the user answers it about a pin."""
    return f"Use the screenshot-inbox skill: I answered you on pin {n} of feedback {item['label']} ({item['path']})"


def pin_thread(entry: dict) -> list[dict]:
    """The conversation about a pin, oldest first: {"from": "agent" | "user",
    "text", "at"}. Entries written before there were threads have only the
    agent's reply, which stands in as the thread."""
    thread = entry.get("thread")
    if isinstance(thread, list):
        return [
            {"from": m["from"], "text": str(m.get("text") or ""), "at": str(m.get("at") or "")}
            for m in thread if isinstance(m, dict) and m.get("from") in ("agent", "user")
        ]
    reply = str(entry.get("reply") or "")
    return [{"from": "agent", "text": reply, "at": str(entry.get("updated_at") or "")}] if reply else []


def deliver_feedback(item: dict, run=subprocess.run, prompt: str | None = None) -> dict:
    """Hand a batch to the coding agent working in the checkout its app is
    served from, through workmux, so the user does not paste the prompt.

    {"sent": True, "worktree": handle} when workmux took it; otherwise
    {"sent": False, "reason": ...} and the user pastes the prompt as before.
    """
    home = item.get("toplevel") or item.get("root") or ""
    if not home or not os.path.isabs(home) or not os.path.isdir(home):
        return {"sent": False, "reason": "it does not say which checkout it came from"}
    if not shutil.which("workmux"):
        return {"sent": False, "reason": "workmux is not installed"}

    def workmux(*args: str, timeout: float) -> subprocess.CompletedProcess:
        return run(["workmux", *args], cwd=home, capture_output=True, text=True, timeout=timeout)

    try:
        r = workmux("list", "--json", timeout=10)
        entries = json.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        entries = None
    if not isinstance(entries, list):
        return {"sent": False, "reason": "workmux list failed"}
    # The worktree that holds the app: the deepest one around its folder.
    here, entry, depth = Path(home).resolve(), None, -1
    for e in entries:
        if not (isinstance(e, dict) and e.get("path")):
            continue
        p = Path(str(e["path"])).resolve()
        if (here == p or here.is_relative_to(p)) and len(p.parts) > depth:
            entry, depth = e, len(p.parts)
    if not entry:
        return {"sent": False, "reason": f"workmux has no worktree at {home}"}
    handle = str(entry.get("handle") or "")
    # Let workmux decide whether there is one agent to send to: the statuses
    # `list` reports are cleared (to "-") while the agent still runs.
    try:
        r = workmux("send", handle, prompt or feedback_prompt(item), timeout=20)
    except (OSError, subprocess.SubprocessError):
        return {"sent": False, "worktree": handle, "reason": "workmux send did not answer"}
    if r.returncode == 0:
        return {"sent": True, "worktree": handle}
    why = {
        3: f"the agent in {handle} is waiting on a dialog",
        4: f"several agents run in {handle}, so it is not clear which one to hand it to",
        5: f"no agent is running in {handle}",
        7: f"the agent in {handle} has exited",
    }.get(r.returncode)
    if not why:
        err = (r.stderr or r.stdout or "").strip().splitlines()
        why = err[0].removeprefix("Error: ") if err else f"workmux send failed ({r.returncode})"
    return {"sent": False, "worktree": handle, "reason": why}


def browser_name(ua: str) -> str:
    """'Chrome 131 on macOS' from a user agent string, or ''."""
    name = ""
    for pattern, label in (
        (r"Edg/(\d+)", "Edge"),
        (r"Firefox/(\d+)", "Firefox"),
        (r"(?:Chrome|CriOS)/(\d+)", "Chrome"),
        (r"Version/(\d+)[\d.]* .*Safari/", "Safari"),
    ):
        m = re.search(pattern, ua)
        if m:
            name = f"{label} {m[1]}"
            break
    for pattern, label in (
        (r"iPhone|iPad", "iOS"),
        (r"Android", "Android"),
        (r"Mac OS X", "macOS"),
        (r"Windows", "Windows"),
        (r"Linux", "Linux"),
    ):
        if re.search(pattern, ua):
            return f"{name} on {label}" if name else label
    return name


def _num(value) -> str:
    """1.0 -> "1", 12.345 -> "12.3"."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "?"
    return f"{value:.1f}".rstrip("0").rstrip(".") if isinstance(value, float) else str(value)


def _rect_text(rect) -> str:
    if not isinstance(rect, dict):
        return ""
    return f"{_num(rect.get('width'))}×{_num(rect.get('height'))} at ({_num(rect.get('x'))}, {_num(rect.get('y'))})"


def _source_line(source, what: str) -> str:
    """One location as a Markdown list item, saying what is at it and how the
    overlay found it."""
    text = source_text(source)
    if not text:
        return ""
    via = {
        "data-src": "data-src",
        "react-debugSource": "React debug info",
        "react-debugStack": "React debug stack, source-mapped",
    }.get(str(source.get("via") or ""), str(source.get("via") or "unknown"))
    note = f"{what}, from {via}" if what else f"from {via}"
    if source.get("approx"):
        note += "; the line may be off"
    return f"`{text}` ({note})"


def _source_what(source) -> str:
    kind, of = source.get("target"), str(source.get("of") or "")
    of = f"`{of}`" if of else ""
    if kind == "element":
        return f"the {of or 'element'} itself"
    if kind == "ancestor":
        return f"its nearest stamped ancestor {of}".rstrip()
    if kind == "component":
        return f"where {of or 'its component'} is used"
    return ""


def _styles_text(styles) -> str:
    if not isinstance(styles, dict):
        return ""
    return "; ".join(f"{k} {v}" for k, v in styles.items() if isinstance(v, (str, int, float)) and str(v) != "")


def _shape_text(shape: dict) -> str:
    kind = shape.get("type")
    if kind == "box":
        return f"a box {_rect_text(shape)}"
    if kind == "arrow":
        return f"an arrow from ({_num(shape.get('x1'))}, {_num(shape.get('y1'))}) to ({_num(shape.get('x2'))}, {_num(shape.get('y2'))})"
    if kind == "pen":
        return f"a freehand mark over {_rect_text(shape.get('bounds'))}"
    return f"a {kind or 'shape'}"


def _relation_text(shape: dict) -> str:
    return {"encloses": "around it", "points-at": "pointing at it", "near": "next to it"}.get(
        str(shape.get("relation") or ""), "next to it"
    )


def feedback_markdown(folder: Path, meta: dict, status: dict, here: dict | None = None) -> str:
    """The batch as Markdown for an agent: where it came from, then one
    section per pin with what it needs to find the code."""
    label = meta.get("label", folder.name)
    states = status.get("pins", {})
    out = [f"# Feedback {label}", ""]
    url, title = str(meta.get("url") or ""), str(meta.get("title") or "")
    out.append(f"- Page: {url or '(unknown)'}" + (f" (“{title}”)" if title else ""))
    ctx = meta.get("context") if isinstance(meta.get("context"), dict) else {}
    if ctx.get("project"):
        where = ctx["project"] + (f" › {ctx['worktree']}" if ctx.get("worktree") else "")
        branch = f", branch {ctx['branch']}" if ctx.get("branch") else ""
        out.append(f"- Project: {where}{branch}; Vite root `{ctx.get('root', '')}`; file paths below are relative to it")
    elif ctx.get("root"):
        out.append(f"- Vite root: `{ctx['root']}`; file paths below are relative to it")
    else:
        out.append("- Source paths: from the page without the Vite plugin; paths are as the dev server serves them (e.g. src/…)")
    home, now_top = batch_home(ctx), str((here or {}).get("toplevel") or "")
    if home and now_top and same_checkout(ctx, Path(now_top).resolve()) is False:
        out.append(
            f"- Heads up: this came from the app served from `{home}`, but you are in `{now_top}`. "
            f"The source paths below are files in `{home}`: edit them there, or ask the user before making the change in this checkout"
        )
    vp = meta.get("viewport") if isinstance(meta.get("viewport"), dict) else {}
    scroll = meta.get("scroll") if isinstance(meta.get("scroll"), dict) else {}
    if vp:
        line = f"- Viewport: {_num(vp.get('width'))}×{_num(vp.get('height'))} CSS px"
        if meta.get("dpr"):
            line += f" at {_num(meta['dpr'])}x"
        if scroll:
            line += f", scrolled to ({_num(scroll.get('x'))}, {_num(scroll.get('y'))})"
        out.append(line)
    try:
        sent = datetime.fromisoformat(str(meta["created_at"]).replace("Z", "+00:00"))
        when = sent.astimezone().strftime("%Y-%m-%d %H:%M") + f" ({ago(time.time() - sent.timestamp())})"
    except (KeyError, ValueError):
        when = "?"
    browser = browser_name(str(meta.get("user_agent") or ""))
    out.append(f"- Sent: {when}" + (f" from {browser}" if browser else ""))
    capture = meta.get("capture") if isinstance(meta.get("capture"), dict) else {}
    method = {
        "display-media": "a real capture of the browser tab (getDisplayMedia)",
        "modern-screenshot": "rendered from the DOM with modern-screenshot, so fonts and effects may differ slightly",
        "html2canvas": "rendered from the DOM with html2canvas, so it may differ from the real page",
    }.get(str(capture.get("method") or ""))
    if meta.get("file") and method:
        size = f"{meta.get('width')}×{meta.get('height')} px, " if meta.get("width") else ""
        out.append(f"- Screenshot: {folder / meta['file']} ({size}{method}; the viewport with the numbered pins and drawings on it)")
    elif meta.get("file"):
        out.append(f"- Screenshot: {folder / meta['file']}")
    else:
        why = f": {capture['error']}" if capture.get("error") else ""
        out.append(f"- Screenshot: none{why}")
    shapes = [s for s in meta.get("shapes") or [] if isinstance(s, dict)]
    pins = [p for p in meta.get("pins") or [] if isinstance(p, dict)]
    # Pins and drawings can come from several pages of the app; the screenshot
    # shows only the page Send was pressed on.
    batch_route = route_of(url)
    pin_routes = [item_route(p, url) for p in pins]
    elsewhere = [pin_number(p, i) for i, p in enumerate(pins) if pin_routes[i] and batch_route and pin_routes[i] != batch_route]
    if elsewhere:
        nums = ", ".join(map(str, elsewhere))
        out.append(
            f"- Pages: pin{'s' if len(elsewhere) > 1 else ''} {nums} {'were' if len(elsewhere) > 1 else 'was'} made on another page "
            f"than `{batch_route}`, where Send was pressed; the screenshot shows only `{batch_route}`"
        )
    if meta.get("note"):
        out += ["", "Overall note:", "", *_quote(str(meta["note"]))]
    open_pins = 0
    states_seen = []
    for i, pin in enumerate(pins):
        n = pin_number(pin, i)
        st = states.get(str(n)) if isinstance(states.get(str(n)), dict) else {}
        state = st.get("status") if st.get("status") in PIN_STATUSES else "open"
        open_pins += state not in CLOSED_STATUSES
        states_seen.append(state)
        out += ["", f"## Pin {n} · {state}", "", *_quote(str(pin.get("note") or "")), ""]
        if n in elsewhere:
            out.append(f"- Page: `{pin_routes[i]}` (not the page in the screenshot)")
        thread = pin_thread(st)
        if len(thread) == 1 and thread[0]["from"] == "agent":
            out.append(f"- Your reply: {thread[0]['text']}")
        elif thread:
            out.append("- Conversation:")
            out += [f"  - {'You' if m['from'] == 'agent' else 'User'}: {m['text']}" for m in thread]
            if thread[-1]["from"] == "user":
                out.append("- The user answered you: act on their answer, then record the pin again")
        source = pin.get("source") if isinstance(pin.get("source"), dict) else {}
        line = _source_line(source, _source_what(source))
        out.append(f"- Source: {line}" if line else "- Source: not found (no data-src and no React debug info); use the selector and HTML")
        for extra in pin.get("also") or []:
            if isinstance(extra, dict) and source_text(extra):
                out.append(f"- Also: {_source_line(extra, _source_what(extra))}")
        comps = [str(c) for c in pin.get("components") or [] if c]
        if comps:
            out.append("- Components: " + " ‹ ".join(comps))
        tag = str(pin.get("tag") or "")
        text = " ".join(str(pin.get("text") or "").split())
        element = f"`<{tag}>`" if tag else "element"
        if text:
            element += f" “{text[:80]}{'…' if len(text) > 80 else ''}”"
        if pin.get("selector"):
            element += f", selector `{pin['selector']}`"
        out.append(f"- Element: {element}")
        if pin.get("rect"):
            out.append(f"- Box: {_rect_text(pin['rect'])} in page CSS px")
        styles = _styles_text(pin.get("styles"))
        if styles:
            out.append(f"- Styles: {styles}")
        drawn = [f"{_shape_text(s)}, {_relation_text(s)}" for s in shapes if s.get("pin") == n]
        if drawn:
            out.append("- Drawn: " + "; ".join(drawn))
        if pin.get("html"):
            out += ["- HTML:", "", "  ```html", *("  " + l for l in str(pin["html"]).splitlines()), "  ```"]

    pinned = {pin_number(p, i) for i, p in enumerate(pins)}
    loose = [s for s in shapes if s.get("pin") not in pinned]
    if loose:
        out += ["", "## Drawings without a pin", ""]
        for s in loose:
            line = f"- {_shape_text(s)}"
            target = s.get("target") if isinstance(s.get("target"), dict) else {}
            if target:
                bits = [f"`<{target['tag']}>`" if target.get("tag") else "", f"selector `{target['selector']}`" if target.get("selector") else ""]
                src = source_text(target.get("source"))
                if src:
                    bits.append(f"source `{src}`")
                line += ", over " + ", ".join(b for b in bits if b)
            route = item_route(s, url, legacy_url=False)
            if route and batch_route and route != batch_route:
                line += f" (on `{route}`, not the page in the screenshot)"
            elif not route and elsewhere:
                line += " (the page it was drawn on was not recorded)"
            out.append(line)

    out += ["", "---", ""]
    if not pins:
        out.append("No pins in this batch; the drawings and note above are the feedback.")
    elif open_pins:
        out.append(
            f"For each pin that is not done or declined: open its Source, make the change, then record it with "
            f"`screenshot-inbox feedback {label} --pin N --status done --reply \"what you changed\"` "
            f"(or `--status question --reply \"your question\"`, or `--status declined --reply \"why not\"` when you will not make the change). "
            f"The user sees the replies next to the pins in the page."
        )
    elif "declined" not in states_seen:
        out.append("Every pin is done.")
    elif "done" not in states_seen:
        out.append("Every pin was declined; nothing is left to change unless the user reopens one.")
    else:
        out.append(f"Every pin is closed: {pin_counts(states_seen)}; nothing is left to change unless the user reopens one.")
    return "\n".join(out) + "\n"


def cmd_feedback(args) -> None:
    store = Store(data_dir())
    here = checkout_of(Path.cwd())
    if args.target.lower() == "list":
        with store.lock:
            items = sorted((i for _, _, i in store._feedback_summaries()), key=lambda i: (i["t"], i["n"]), reverse=True)
        for i in items:
            i["here"] = same_checkout(i, here) is True
        total = len(items)
        if args.here:
            items = [i for i in items if i["here"]]
        if args.json:
            print(json.dumps(items, indent=2, ensure_ascii=False))
            return
        if not total:
            print("No feedback yet. Press Alt+A in an app with annotate.js, pin something and press Send.")
            return
        if not items:
            print(f"No feedback from this checkout ({here}); `feedback list` shows all {total}.")
            return
        now = time.time()
        counts = [
            f"{len(i['pins'])} pin{'s' if len(i['pins']) != 1 else ''}"
            + (f", {pin_counts(p['status'] for p in i['pins'])}" if i["pins"] else "")
            for i in items
        ]
        # As wide as the longest count, so the pages line up.
        width = max(map(len, counts), default=0)
        for i, count in zip(items, counts):
            page = re.sub(r"^https?://", "", i["url"])
            where = ", ".join(filter(None, [i["project"] + (f" › {i['worktree']}" if i["worktree"] else ""), "this checkout" if i["here"] else ""]))
            print(f"{i['label']:<4} {ago(now - i['t'] / 1000):<9} {count:<{width}} {page}" + (f"  ({where})" if where else ""))
        return
    if args.here:
        raise UserError("--here only goes with `feedback list`")
    folder = store.feedback_folder(args.target, here)
    if is_latest(args.target):
        meta, _ = store.read_feedback(folder)
        ctx = meta.get("context") if isinstance(meta.get("context"), dict) else {}
        if same_checkout(ctx, here) is False:
            where = (ctx.get("project") or "") + (f" › {ctx['worktree']}" if ctx.get("worktree") else "")
            print(
                f"note: no feedback from this checkout ({here}); {folder.name} is the newest from anywhere"
                + (f", from {where}" if where else ""),
                file=sys.stderr,
            )
    if args.pin is not None or args.status or args.reply is not None:
        if args.pin is None:
            raise UserError("--status and --reply need --pin N")
        if not args.status and args.reply is None:
            raise UserError("--pin needs --status and/or --reply")
        if args.status == "declined" and not (args.reply or "").strip():
            raise UserError(f"declining pin {args.pin} needs a reason: --reply \"why you won't change it\"")
        entry = store.set_pin(folder, args.pin, args.status, args.reply)
        print(f"{folder.name} pin {args.pin}: {entry.get('status', 'open')}" + (f" — {entry['reply']}" if entry.get("reply") else ""))
        return
    try:
        meta, status = store.read_feedback(folder)
    except (OSError, ValueError) as e:
        raise UserError(f"cannot read {folder / 'batch.json'}: {e}") from e
    if args.json:
        print(json.dumps({**meta, "status": status, "path": str(folder)}, indent=2, ensure_ascii=False))
        return
    # To warn when the batch came from another checkout than the one we are in.
    print(feedback_markdown(folder, meta, status, {"toplevel": str(here)}), end="")


def questions_markdown(folder: Path, qs: list[dict]) -> str:
    """The user's questions on a report, for the agent to answer."""
    spec, meta = _load_json(folder / "spec.json"), report_meta(folder)
    out = [f"# Questions on the whiteboard report: {spec.get('title') or folder.name}", ""]
    out.append(f"Report: {folder} (spec.json holds its pins, chapters and verdict; hunks.json the diff)")
    if meta:
        sha = str(meta.get("head_sha") or "")[:9]
        out.append(f"Change: {meta.get('repo_name', '')} · {meta.get('base', '')} → {meta.get('head', '')}" + (f" ({sha})" if sha else "")
                   + (f", checkout {meta['repo']}" if meta.get("repo") else ""))
    if not qs:
        out += ["", "No questions yet. The user asks them from the report's page, served by the inbox at /wb/."]
        return "\n".join(out) + "\n"
    for q in qs:
        out += ["", f"## {q['label']} · {q['title'] or q['target']}" + (" — waiting for your answer" if q["waiting"] else ""), ""]
        out.append(f"About: `{q['target']}`")
        if q["context"]:
            out += [""] + _quote(q["context"])
        for m in q["thread"]:
            out += ["", f"**{'User' if m['from'] == 'user' else 'You'}** · {m['at']}", "", m["text"]]
    waiting = [q["label"] for q in qs if q["waiting"]]
    out.append("")
    if waiting:
        out.append(
            f"Waiting for your answer: {', '.join(waiting)}. Answer each with "
            f"`screenshot-inbox questions {folder} --q N --reply \"your answer\"`. "
            "The user reads it on the report's page, under the question; markdown works."
        )
    else:
        out.append("Every question is answered.")
    return "\n".join(out) + "\n"


def cmd_questions(args) -> None:
    store = Store(data_dir(), whiteboard_dir())
    if args.report == "list":
        with store.lock:
            items = sorted((i for _, _, i in store._report_summaries()), key=lambda i: i["t"], reverse=True)
        if args.json:
            print(json.dumps(items, indent=2, ensure_ascii=False))
            return
        if not items:
            print(f"No whiteboard reports in {store.whiteboards}.")
            return
        now = time.time()
        for i in items:
            count = f"{i['questions']} question{'s' if i['questions'] != 1 else ''}" + (f", {i['waiting']} waiting" if i["waiting"] else "")
            print(f"{i['id']:<40} {ago(now - i['t'] / 1000):<9} {count:<24} {i['title']}")
        return
    folder = store.report_folder(args.report)
    if args.q is not None or args.reply is not None:
        if args.q is None or not args.reply:
            raise UserError("answer with both --q N and --reply TEXT")
        q = add_message(folder, "agent", args.reply, n=args.q)
        print(f"{q['label']}: answered — the user sees it on the report's page")
        return
    qs = read_questions(folder)
    if args.json:
        print(json.dumps({"report": str(folder), "questions": qs}, indent=2, ensure_ascii=False))
        return
    print(questions_markdown(folder, qs), end="")


def _fenced(text: str, lang: str = "") -> list[str]:
    fence = "`" * max(3, max((len(m) for m in re.findall(r"`+", text)), default=0) + 1)
    return [fence + lang, *text.rstrip("\n").splitlines(), fence]


def review_markdown(folder: Path, review: dict, others: list[str]) -> str:
    """A review of a report, for the agent to give verdicts on and address."""
    spec, meta = _load_json(folder / "spec.json"), report_meta(folder)
    cs = review["comments"]
    out = [f"# Review {review['label']} on the whiteboard report: {spec.get('title') or folder.name}", ""]
    out.append(f"Report: {folder} (spec.json holds its pins; hunks.json the diff)")
    if meta:
        sha = str(meta.get("head_sha") or "")[:9]
        out.append(f"Change: {meta.get('repo_name', '')} · {meta.get('base', '')} → {meta.get('head', '')}" + (f" ({sha})" if sha else "")
                   + (f", checkout {meta['repo']}" if meta.get("repo") else ""))
    out.append(f"Sent {review['created_at']}, {len(cs)} comment{'s' if len(cs) != 1 else ''}"
               + (f". Other reviews: {', '.join(others)}" if others else ""))
    if review["summary"]:
        out += ["", "The user's note on the whole review:", ""] + _quote(review["summary"])
    for c in cs:
        where = f"`{c['file']}:{c['lines']}`" + (" (old file)" if c["side"] == "old" else "") if c["target"] == "lines" else f"`{c['target']}` {c['title']}"
        state = "needs your verdict" if c["status"] == "open" else c["status"] + (" — the user replied" if c["waiting"] else "")
        out += ["", f"## {c['label']} · {c['kind'].capitalize()} · {where} — {state}", ""]
        if c["excerpt"]:
            out += _fenced(c["excerpt"], "diff") + [""]
        elif c["context"]:
            out += _quote(c["context"]) + [""]
        for i, m in enumerate(c["thread"]):
            out += ([""] if i else []) + [f"**{'User' if m['from'] == 'user' else 'You'}** · {m['at']}", "", m["text"]]
    cmd = f"screenshot-inbox review {folder} {review['label']} --c N"
    pending = [c["label"] for c in cs if c["status"] == "open"]
    todo = [c["label"] for c in cs if c["status"] == "will-change" and not c["waiting"]]
    replied = [c["label"] for c in cs if c["status"] != "open" and c["waiting"]]
    asked = [c["label"] for c in cs if c["status"] == "question" and not c["waiting"]]
    out.append("")
    if pending:
        out.append(
            f"No verdict yet: {', '.join(pending)}. Give every comment a verdict before you change any code: "
            f"`{cmd} --status will-change|not-a-bug|question --reply \"...\"`. "
            "not-a-bug needs evidence (file:line, a test, a command you ran); question asks the user for input. "
            "Change asks for a change, Concern says something may be wrong, Nit is minor."
        )
    if todo:
        out.append(f"{'Then change' if pending else 'Change'} the code for {', '.join(todo)}, and record each: "
                   f"`{cmd} --status done --reply \"Done in <commit>: ...\"` (name the commit or a file:line).")
    if replied:
        out.append(f"The user replied on {', '.join(replied)}: read the conversation and record a verdict again.")
    if asked:
        out.append(f"Waiting for the user's answer on {', '.join(asked)}; nothing to do there until they reply.")
    if not (pending or todo or replied or asked):
        out.append("Every comment has a verdict and nothing is left to change. The user reads them on the report's page.")
    return "\n".join(out) + "\n"


def cmd_review(args) -> None:
    store = Store(data_dir(), whiteboard_dir())
    folder = store.report_folder(args.report)
    rs = read_reviews(folder)
    if args.c is not None or args.status or args.reply is not None:
        if args.c is None or not args.status or not args.reply:
            raise UserError("record a verdict with --c N, --status and --reply TEXT")
    if not args.review and not rs:
        if args.json:
            print(json.dumps({"report": str(folder), "reviews": []}, indent=2, ensure_ascii=False))
        else:
            print(f"No reviews on {folder} yet. The user sends them from the report's page, served by the inbox at /wb/.")
        return
    m = re.fullmatch(r"R?([1-9][0-9]*)", (args.review or "").upper())
    if args.review and not m:
        raise UserError(f"a review is R1, R2…, not {args.review!r}")
    review = _find_review(rs, int(m[1])) if m else rs[-1]
    if args.c is not None:
        c = review_reply(folder, "agent", review["n"], args.c, args.reply, args.status)
        print(f"{review['label']} {c['label']}: {c['status']} — the user sees it on the report's page")
        return
    if args.json:
        print(json.dumps({"report": str(folder), "review": review}, indent=2, ensure_ascii=False))
        return
    print(review_markdown(folder, review, [r["label"] for r in rs if r["n"] != review["n"]]), end="")


def cmd_prune(args) -> None:
    store = Store(data_dir())
    old, archives = store.prune(parse_duration(args.older_than), dry_run=args.dry_run)
    plans = store.plans.prune(parse_duration(args.older_than), dry_run=args.dry_run)
    verb = "Would delete" if args.dry_run else "Deleted"
    print(f"{verb} {len(old)} agent screenshot(s), {len(archives)} archived inbox(es) and {len(plans)} approved plan(s) older than {args.older_than}.")
    for i in plans:
        print(f"  {i['label']}  {i['title']}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="screenshot-inbox",
        description="Pass screenshots between you and your coding agents. With no command, serves the web page.",
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("serve", help="serve the web page (the default)")
    p.add_argument("--host", default="127.0.0.1", help="address to bind (default 127.0.0.1)")
    p.add_argument("--port", type=int, help=f"port (default $SCREENSHOT_INBOX_PORT or {DEFAULT_PORT})")
    p.add_argument("--no-deliver", action="store_true", help="do not hand feedback batches to the agent through workmux; the user pastes the prompt")
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("push", help="publish agent screenshots")
    p.add_argument("images", nargs="+", metavar="IMAGE", help="PNG, JPEG, GIF or WebP files; several make one group")
    p.add_argument("--kind", required=True, choices=KINDS, help="live: a real capture of the running app; mock: anything else")
    p.add_argument("--title", required=True, help=f"what it shows, at most {MAX_TITLE} characters")
    p.add_argument("--desc", help="what it shows, what changed, what to look at")
    p.add_argument("--url", help="the page or app that was captured")
    p.add_argument("--tags", help="comma-separated tags")
    p.add_argument("--ref", help="the inbox label this answers, e.g. C")
    p.add_argument("--project", help="override the repo name detected from git")
    p.add_argument("--worktree", help="override the worktree name detected from git")
    p.add_argument("--agent", help="the agent's name (detected for Claude Code)")
    p.add_argument("--json", action="store_true", help="print the stored metadata as JSON")
    p.set_defaults(func=cmd_push)

    p = sub.add_parser("list", help="list agent screenshots, or the inbox with --inbox")
    p.add_argument("--inbox", action="store_true", help="list your inbox instead")
    p.add_argument("--since", help="only newer than this, e.g. 15m, 4h")
    p.add_argument("--project")
    p.add_argument("--worktree")
    p.add_argument("--limit", type=int, default=20, help="at most this many (default 20, 0 for all)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("path", help="print the file of inbox screenshots, e.g. C or latest")
    p.add_argument("labels", nargs="+", metavar="LABEL")
    p.set_defaults(func=cmd_path)

    p = sub.add_parser("feedback", help="print feedback sent from the browser overlay, e.g. F3, latest or list")
    p.add_argument("target", nargs="?", default="latest", metavar="F3|latest|list|PATH")
    p.add_argument("--pin", type=int, metavar="N", help="the pin to update")
    p.add_argument("--status", choices=PIN_STATUSES, help="mark the pin open, done, question or declined (declined needs --reply with the reason)")
    p.add_argument("--reply", help="what you did, your question or why you declined; the user sees it next to the pin")
    p.add_argument("--json", action="store_true", help="print the stored batch as JSON")
    p.add_argument("--here", action="store_true", help="with list: only batches from the checkout you are in")
    p.set_defaults(func=cmd_feedback)

    p = sub.add_parser("questions", help="print the user's questions on a whiteboard report, or answer one")
    p.add_argument("report", nargs="?", default="list", metavar="REPORT|list", help="the report's folder, or <repo>/<report>; list shows every report")
    p.add_argument("--q", type=int, metavar="N", help="the question to answer, e.g. 2 for Q2")
    p.add_argument("--reply", help="your answer; the user reads it on the report's page")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_questions)

    p = sub.add_parser("review", help="print a review the user sent on a whiteboard report, or record a verdict on a comment")
    p.add_argument("report", metavar="REPORT", help="the report's folder, or <repo>/<report>")
    p.add_argument("review", nargs="?", metavar="R1", help="the review (default: the latest)")
    p.add_argument("--c", type=int, metavar="N", help="the comment to record a verdict on, e.g. 2 for C2")
    p.add_argument("--status", choices=VERDICTS, help="will-change before any edit; done once changed; not-a-bug; question")
    p.add_argument("--reply", help="why, with evidence; for done, the commit or file:line")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("plan", help="put a plan or doc up for the user's review, or read their notes on it")
    p.add_argument("target", nargs="?", default="list", metavar="FILE|-|P7|latest|list|clear",
                   help="a markdown file (or - for stdin) to publish; a plan to print with the user's notes; list shows every plan; clear archives them all")
    p.add_argument("--gate", action="store_true", help="hold Edit and Write in this checkout until the user approves (needs the plan-guard hook)")
    p.add_argument("--title", help="override the title (default: the doc's first heading)")
    p.add_argument("--plan", metavar="P7", help="publish as the next version of this plan (needed for stdin)")
    p.add_argument("--release", action="store_true", help="with a plan: stop holding edits for it")
    p.add_argument("--agent", help="the agent's name (detected for Claude Code)")
    p.add_argument("--json", action="store_true")
    p.add_argument("--here", action="store_true", help="with list: only plans from the checkout you are in")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("plan-guard", help="Claude Code PreToolUse hook: refuse edits while a gated plan waits for review")
    p.set_defaults(func=cmd_plan_guard)

    p = sub.add_parser("plan-hook", help="Claude Code PermissionRequest hook on ExitPlanMode: review the plan in the inbox")
    p.add_argument("--timeout", type=float, default=86400, help="seconds to wait for a decision (default a day)")
    p.add_argument("--poll", type=float, default=1, help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_plan_hook)

    p = sub.add_parser("prune", help="delete old agent screenshots, archived inboxes and approved plans")
    p.add_argument("--older-than", required=True, metavar="AGE", help="e.g. 12h, 7d")
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_prune)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help")):
        argv = ["serve", *argv]
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except UserError as e:
        print(f"screenshot-inbox: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
