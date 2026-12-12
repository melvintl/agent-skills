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
import json
import math
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

DEFAULT_DIR = "/tmp/screenshot-inbox"
DEFAULT_PORT = 8877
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
ID_RE = re.compile(r"[0-9a-f]{12}")
LABEL_RE = re.compile(r"[A-Z]+")
FEEDBACK_RE = re.compile(r"F([1-9][0-9]{0,5})")
MAX_FEEDBACK = 64 * 1024 * 1024
MAX_FIELD = 8000
MAX_REPLY = 2000
PIN_STATUSES = ("open", "done", "question")
# The browser overlay, served at /annotate.js for apps on other localhost ports.
ANNOTATE_JS = Path(__file__).resolve().parent / "annotate" / "annotate.js"
# The inbox page (served at /) and a plan's review page (/plan/P<n>), each an
# .html file that loads its .css and .js from /web/<name>. Read on every
# request, so an edit shows on reload without restarting the viewer.
WEB = Path(__file__).resolve().parent / "web"
PAGES = ("inbox", "plan")
# The files /web/<name> serves, and their types.
WEB_FILES = {f"{page}.{ext}": ctype for page in PAGES
             for ext, ctype in (("css", "text/css; charset=utf-8"), ("js", "text/javascript; charset=utf-8"))}
# Paths a page on another localhost port may call (see Handler._cors_origin).
CORS_PATHS = ("/api/feedback", "/api/feedback/status", "/api/feedback/answer")
# Whiteboard reports are served at /wb/<repo>/<report>/; these parts name them.
REPORT_PART_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,199}")
# The files of a report the page serves, and their types.
REPORT_FILES = {"index.html": "text/html; charset=utf-8", "screenshot.png": "image/png", "screenshot-deep.png": "image/png"}
MAX_QUESTIONS = 500


class UserError(Exception):
    """A problem to report in one line, without a traceback."""


# ---------------------------------------------------------------- settings


def data_dir() -> Path:
    return Path(os.environ.get("SCREENSHOT_INBOX_DIR") or DEFAULT_DIR).expanduser()


def default_port() -> int:
    value = os.environ.get("SCREENSHOT_INBOX_PORT") or str(DEFAULT_PORT)
    if not value.isdigit():
        raise UserError(f"SCREENSHOT_INBOX_PORT is not a port number: {value}")
    return int(value)


def read_page(name: str) -> str:
    """The HTML of a page in WEB, before its boot data is put in."""
    return (WEB / f"{name}.html").read_text(encoding="utf-8")


def check_pages() -> None:
    """Stop the viewer at startup, not on the first request, when a page's
    file is missing (a partial checkout, or a broken symlink)."""
    for name in [f"{page}.html" for page in PAGES] + list(WEB_FILES):
        if not (WEB / name).is_file():
            raise UserError(f"{WEB / name} is missing")


def whiteboard_dir() -> Path:
    """Where the whiteboard skill writes its reports, as <repo>/<report>/."""
    if os.environ.get("WHITEBOARD_DIR"):
        return Path(os.environ["WHITEBOARD_DIR"]).expanduser()
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "whiteboard"


def ensure_root(root: Path) -> Path:
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError as e:
        raise UserError(f"cannot create {root}: {e.strerror}") from e
    if hasattr(os, "getuid") and root.stat().st_uid != os.getuid():
        raise UserError(
            f"{root} belongs to another user; point SCREENSHOT_INBOX_DIR at a directory of your own"
        )
    return root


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


def new_id() -> str:
    return secrets.token_hex(6)


def slugify(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return slug[:48].rstrip("-") or "screenshot"


def path_part(name: str) -> str:
    """A repo or worktree name made safe as one path component."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.") or "_"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def epoch_ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000)


def parse_duration(text: str) -> float:
    """'90s', '15m', '4h', '7d', '2w' -> seconds."""
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhdw])\s*", text.lower())
    if not m:
        raise UserError(f"not a duration: {text!r} (use e.g. 30m, 4h, 7d)")
    return float(m[1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[m[2]]


def ago(seconds: float) -> str:
    if seconds < 45:
        return "just now"
    if seconds < 3600:
        return f"{max(1, int(seconds // 60))}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    return f"{int(seconds // 86400)}d ago"


def write_atomic(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def write_json(path: Path, obj: dict) -> None:
    write_atomic(path, (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode())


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


def loopback_origin(origin: str) -> bool:
    """True for http(s)://localhost:PORT, 127.x.x.x or [::1]: a page on this
    machine, or forwarded to it over SSH."""
    try:
        u = urlsplit(origin)
        host = u.hostname or ""
    except ValueError:
        return False
    return u.scheme in ("http", "https") and (host in LOOPBACK or host.startswith("127."))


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


def pin_number(pin: dict, index: int) -> int:
    n = pin.get("n")
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else index + 1


def is_latest(ref: str) -> bool:
    """Whether a feedback reference means the newest batch."""
    return re.sub(r"(?i)^\s*feedback\s*", "", ref).strip().upper() in ("LATEST", "LAST", "NEWEST")


# --------------------------------------------------------------------- git


def git_context(cwd: Path) -> dict:
    """The repo, worktree and branch that cwd belongs to, or {} outside git.

    The repo is named after the main checkout, found through the common git
    directory, so every worktree of a repo shares one name. The main checkout
    itself is reported as worktree "main".
    """

    def git(*args: str) -> str | None:
        try:
            r = subprocess.run(
                ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=5
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout.strip() if r.returncode == 0 else None

    out = git("rev-parse", "--path-format=absolute", "--git-common-dir", "--show-toplevel")
    lines = out.splitlines() if out else []
    if len(lines) != 2:
        return {}
    common, top = Path(lines[0]).resolve(), Path(lines[1]).resolve()
    main = common.parent if common.name == ".git" else common
    name = main.name[:-4] if main.name.endswith(".git") else main.name
    return {
        "project": name,
        "worktree": "main" if top == main else top.name,
        "branch": git("symbolic-ref", "--short", "-q", "HEAD") or "",
    }


def checkout_of(cwd: Path) -> Path:
    """The top of the git checkout cwd is in, or cwd itself outside git."""
    try:
        r = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"], cwd=cwd, capture_output=True, text=True, timeout=5
        )
    except (OSError, subprocess.SubprocessError):
        return cwd.resolve()
    top = r.stdout.strip()
    return Path(top).resolve() if r.returncode == 0 and top else cwd.resolve()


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


def detect_agent() -> str:
    return "claude" if os.environ.get("CLAUDECODE") else ""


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


# ------------------------------------------------------------------- plans

# A plan, or any markdown doc, the user reviews before the agent goes on:
# plans/P<n>/plan.json holds its source, versions and the user's decisions,
# and plans/P<n>/v<k>.md each version's text. The CLI (publish, the hooks)
# and the server (the user's decision) both write plan.json, under a lock.
PLAN_RE = re.compile(r"P([1-9][0-9]{0,5})")
MAX_PLAN = 1024 * 1024
MAX_PLAN_NOTES = 200
MAX_PLAN_THUMB = 200 * 1024  # a plan picture's thumbnail for its card, drawn by the plan page
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
PLAN_SOURCES = ("file", "message", "plan-mode")
NOTE_KINDS = ("comment", "remove", "answer", "general")
PLAN_DECISIONS = ("changes", "approved")


@contextlib.contextmanager
def _plan_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def plan_title(text: str, fallback: str) -> str:
    """The doc's first heading, else the fallback (a file name)."""
    for line in text.splitlines():
        m = re.match(r"\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if m:
            return m[1].strip()[:120]
    return fallback.strip()[:120] or "Untitled plan"


def plan_status(plan: dict) -> str:
    """waiting (for the user), changes (requested; the agent revises) or approved."""
    v = len(plan.get("versions") or [])
    review = next((r for r in reversed(plan.get("reviews") or []) if r.get("v") == v), None)
    return review["decision"] if review else "waiting"


def plan_review(plan: dict, v: int) -> dict | None:
    return next((r for r in reversed(plan.get("reviews") or []) if r.get("v") == v), None)


def _pid_alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
    except (OSError, ValueError, TypeError):
        return False
    return True


def plan_hook_waiting(plan: dict) -> bool:
    """Whether a plan-mode hook still waits on the newest version, so the
    decision goes back as its answer rather than as a new turn."""
    hook = plan.get("hook") if isinstance(plan.get("hook"), dict) else {}
    return hook.get("v") == len(plan.get("versions") or []) and _pid_alive(hook.get("pid"))


# A plan can carry its picture: a ```whiteboard block of JSON at the end of
# its markdown, in the shape of a whiteboard spec (see the screenshot-inbox
# skill). The page draws it in the browser. Publishing only runs cheap checks
# (it parses, pins sit on real nodes, one `git grep` for the symbols), and
# every problem is a warning shown on the page; the text is always published.
SPEC_FENCE = re.compile(r"^```whiteboard[ \t]*\r?\n(.*?)^```[ \t]*$", re.M | re.S)
SPEC_CHANGES = ("added", "changed", "removed")
SPEC_PIN_KINDS = ("risk", "question", "decision")
MAX_SPEC_WARNINGS = 30
# The name a line defines, for the symbol check: `def x`, `class X`, `x = …`.
SPEC_DEF = re.compile(r"(?:def|class|function|func|fn|const|let|var|type|interface|struct|enum)\s+([A-Za-z_$][\w$]*)|^([A-Za-z_$][\w$]*)\s*=")
# Words in a Mermaid source that are syntax, not node ids.
MERMAID_WORDS = {"flowchart", "graph", "td", "tb", "bt", "lr", "rl", "subgraph", "end", "classdef", "class", "style",
                 "click", "linkstyle", "direction", "statediagram", "statediagram-v2", "state", "note", "as", "of",
                 "left", "right", "over", "sequencediagram", "participant", "actor", "alt", "else", "opt", "loop",
                 "par", "and", "rect", "critical", "break", "autonumber", "activate", "deactivate"}
_FLOW_NODE = re.compile(r"(?<![\w-])([A-Za-z_][\w-]*)\s*(?:\(\[|\[\[|\[\(|\(\(|\{\{|\[|\(|\{|>)"
                        r"\s*\"?([^\"\]\)\}\n|]*?)\"?\s*(?:\]\)|\]\]|\)\]|\)\)|\}\}|\]|\)|\})")


def plan_split(text: str) -> tuple[str, str | None]:
    """(the markdown without its whiteboard block, the last block's JSON or None)."""
    blocks = list(SPEC_FENCE.finditer(text))
    if not blocks:
        return text, None
    m = blocks[-1]
    return (text[:m.start()] + text[m.end():]).rstrip() + "\n", m[1]


def mermaid_nodes(src: str) -> dict[str, str]:
    """id -> label for the nodes a Mermaid diagram draws: flowchart nodes,
    states and sequence participants. A bare id is its own label."""
    src = str(src or "")
    head = (src.strip().split("\n", 1)[0].strip().split() or [""])[0].lower()
    out: dict[str, str] = {}
    if head == "sequencediagram":
        for m in re.finditer(r"^\s*(?:participant|actor)\s+([\w-]+)(?:\s+as\s+(.+?))?\s*$", src, re.M):
            out[m[1]] = (m[2] or m[1]).strip()
        return out
    if head.startswith("statediagram"):
        for m in re.finditer(r'^\s*state\s+"([^"]+)"\s+as\s+([\w-]+)', src, re.M):
            out[m[2]] = m[1]
        for m in re.finditer(r"^\s*(\[\*\]|[\w-]+)\s*-->\s*(\[\*\]|[\w-]+)", src, re.M):
            for s in (m[1], m[2]):
                if s != "[*]":
                    out.setdefault(s, s)
        return out
    body = re.sub(r"\|[^|\n]*\|", " ", src.split("\n", 1)[1] if "\n" in src else "")  # edge labels
    body = re.sub(r"-[-.]\s+[^-\n>]+?\s+-?[-.]+>", " --> ", body)  # A -- text --> B
    for m in _FLOW_NODE.finditer(body):
        if m[1].lower() not in MERMAID_WORDS:
            out.setdefault(m[1], m[2].strip() or m[1])
    for line in body.splitlines():
        line = re.sub(r":::[\w-]+", "", line.split("%%", 1)[0]).strip()
        if not line or line.split()[0].lower() in ("classdef", "class", "style", "click", "linkstyle", "subgraph", "direction"):
            continue
        for tok in re.findall(r"(?<![\w\"\[\(\{>-])([A-Za-z_][\w-]*)(?![\w\[\(\{>\"-])", _FLOW_NODE.sub(r"\1", line)):
            if tok.lower() not in MERMAID_WORDS:
                out.setdefault(tok, tok)
    return out


def _spec_diagrams(spec: dict) -> list[tuple[str, dict]]:
    """(key, diagram) for every diagram in a plan spec: before, after, step:<id>."""
    arch = spec.get("architecture") if isinstance(spec.get("architecture"), dict) else {}
    out = [(k, arch[k]) for k in ("before", "after") if isinstance(arch.get(k), dict)]
    for i, step in enumerate(spec.get("steps") or []):
        if isinstance(step, dict) and isinstance(step.get("diagram"), dict):
            out.append((f"step:{step.get('id') or i + 1}", step["diagram"]))
    return out


def _find_node(nodes: dict[str, str], ref: str) -> str | None:
    """The id of the node a pin or note names, by its label or its id."""
    key = " ".join(str(ref or "").split()).lower()
    for nid, label in nodes.items():
        if key in (nid.lower(), " ".join(label.split()).lower()):
            return nid
    return None


def _ref_file(ref) -> tuple[str, str, bool]:
    """(path, symbol, new) for a planned ref: "path", "path::symbol",
    "path:120" or "+path::symbol" (+ marks something the plan adds)."""
    ref = str(ref or "").strip()
    new = ref.startswith("+")
    path, _, sym = ref.lstrip("+").partition("::")
    path = re.sub(r":L?\d+(?:-\d+)?$", "", path)
    return path.strip(), re.sub(r":L?\d+(?:-\d+)?$", "", sym).strip(), new


def _option_label(o) -> str:
    """A question pin's option is its label, or {"label", "description"}."""
    if isinstance(o, dict):
        o = o.get("label")
    return o.strip() if isinstance(o, str) else ""


def open_questions(body: str) -> list[str]:
    """The items listed under a heading that names questions, in order: what
    the page gives an answer box, and what a question pin's `ask` counts."""
    out, inq = [], False
    for line in body.splitlines():
        h = re.match(r"\s{0,3}#{1,6}\s+(.*)", line)
        if h:
            inq = "question" in h[1].lower()
            continue
        m = re.match(r"\s{0,3}(?:[-*+]|\d+[.)])\s+(.*)", line)
        if inq and m:
            out.append(m[1].strip())
    return out


def plan_spec(text: str) -> tuple[dict | None, list[str]]:
    """The plan's whiteboard block parsed, and what is wrong with it. Checks
    nothing outside the text, so the page can run it on every read."""
    body, src = plan_split(text)
    if src is None:
        return None, []
    try:
        spec = json.loads(src)
    except ValueError as e:
        return None, [f"The whiteboard block is not valid JSON ({e}); the plan shows as text only."]
    if not isinstance(spec, dict):
        return None, ["The whiteboard block must be a JSON object; the plan shows as text only."]
    arch = spec.get("architecture")
    if not (isinstance(arch, dict) and isinstance(arch.get("after"), dict) and str(arch["after"].get("mermaid") or "").strip()):
        return None, ["The whiteboard block has no architecture.after diagram; the plan shows as text only."]
    warnings: list[str] = []
    if len(SPEC_FENCE.findall(text)) > 1:
        warnings.append("The plan has more than one whiteboard block; only the last one is drawn.")
    questions = open_questions(body)
    headings = {" ".join(m[1].split()).lower() for m in re.finditer(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", body, re.M)}
    seen_pins: set[str] = set()
    refs: list[tuple[str, str]] = []

    def check_pins(where: str, pins, nodes: dict | None):
        for p in pins if isinstance(pins, list) else []:
            if isinstance(p, str) and nodes is None:
                refs.append((where, p))  # a step listing a pin drawn on a diagram
                continue
            if not isinstance(p, dict):
                warnings.append(f"{where}: a pin is not an object")
                continue
            name = p.get("label") or p.get("id") or "?"
            if p.get("kind") not in SPEC_PIN_KINDS:
                warnings.append(f"{where}: pin “{name}” has kind {p.get('kind')!r}; use risk, question or decision")
            if nodes is not None and p.get("node") and not _find_node(nodes, p["node"]):
                warnings.append(f"{where}: pin “{name}” is on “{p['node']}”, which is not a node in that diagram")
            if p.get("id"):
                if p["id"] in seen_pins:
                    warnings.append(f"{where}: two pins have the id {p['id']!r}")
                seen_pins.add(p["id"])
            if p.get("kind") == "question" and "ask" in p and not (type(p["ask"]) is int and 1 <= p["ask"] <= len(questions)):
                warnings.append(f"{where}: question “{name}” has ask {p['ask']!r}, but the plan lists "
                                f"{len(questions)} open question{'s' if len(questions) != 1 else ''}")
            if p.get("kind") == "question":
                labels = [_option_label(o) for o in p.get("options") or [] if _option_label(o)]
                if len(labels) != len(p.get("options") or []):
                    warnings.append(f"{where}: question “{name}” has an option that is neither text nor an object with a label")
                if p.get("recommended") and " ".join(str(p["recommended"]).split()).lower() not in {" ".join(x.split()).lower() for x in labels}:
                    warnings.append(f"{where}: question “{name}” recommends “{p['recommended']}”, which is not one of its options")

    for key, d in _spec_diagrams(spec):
        if not str(d.get("mermaid") or "").strip():
            warnings.append(f"{key}: the diagram has no mermaid source")
            continue
        nodes = mermaid_nodes(d["mermaid"])
        for field in ("notes", "code"):
            for label in (d.get(field) or {}) if isinstance(d.get(field), dict) else {}:
                if not _find_node(nodes, label):
                    warnings.append(f"{key}: {field} for “{label}”, which is not a node in that diagram")
        check_pins(key, d.get("pins"), nodes)
    for i, step in enumerate(spec.get("steps") or []):
        if not isinstance(step, dict):
            warnings.append(f"step {i + 1} is not an object")
            continue
        check_pins(f"step:{step.get('id') or i + 1}", step.get("pins"), None)
        sec = " ".join(str(step.get("section") or "").split()).lower()
        if sec and sec not in headings:
            warnings.append(f"step:{step.get('id') or i + 1}: section “{step['section']}” is not a heading in the plan")
    for where, pid in refs:
        if pid not in seen_pins:
            warnings.append(f"{where}: lists pin {pid!r}, which no diagram or step defines")
    for f in spec.get("files") or []:
        if not (isinstance(f, dict) and f.get("path")):
            warnings.append("files: every entry needs a path")
        elif f.get("change", "changed") not in SPEC_CHANGES:
            warnings.append(f"files: {f['path']} has change {f.get('change')!r}; use added, changed or removed")
    return spec, warnings[:MAX_SPEC_WARNINGS]


def plan_targets(spec: dict) -> dict[str, dict]:
    """path -> {"change", "role", "symbols": {name: change}, "listed"} for
    every file the spec names: its files list, and every step's touches and
    node's code refs. A file only ever named with + is new; `listed` says the
    files list gave its change explicitly."""
    out: dict[str, dict] = {}
    for f in spec.get("files") or []:
        if isinstance(f, dict) and f.get("path"):
            path, _, plus = _ref_file(f["path"])
            t = out.setdefault(path, {"change": "changed", "role": "", "symbols": {}, "listed": True})
            t["change"] = f.get("change") if f.get("change") in SPEC_CHANGES else "added" if plus else "changed"
            t["role"] = str(f.get("role") or "")
            for sym, ch in (f.get("symbols") or {}).items() if isinstance(f.get("symbols"), dict) else []:
                t["symbols"][str(sym)] = ch if ch in SPEC_CHANGES else "changed"
    refs = [r for s in spec.get("steps") or [] if isinstance(s, dict) for r in s.get("touches") or []]
    refs += [r for _, d in _spec_diagrams(spec) if isinstance(d.get("code"), dict)
             for v in d["code"].values() for r in (v if isinstance(v, list) else [v])]
    for ref in refs:
        path, sym, new = _ref_file(ref)
        if not path:
            continue
        t = out.setdefault(path, {"change": "added" if new else "changed", "role": "", "symbols": {}, "listed": False})
        if not t["listed"] and not new:
            t["change"] = "changed"
        if sym:
            t["symbols"].setdefault(sym, "added" if new else "changed")
    return out


def plan_footprint(spec: dict) -> list[dict]:
    """The files the plan touches, each with how many steps touch it: a
    count of the plan's own steps, not a guess at the size of the work."""
    targets = plan_targets(spec)
    steps: dict[str, set] = {p: set() for p in targets}
    for i, s in enumerate(spec.get("steps") or []):
        if not isinstance(s, dict):
            continue
        refs = list(s.get("touches") or [])
        code = (s.get("diagram") or {}).get("code") if isinstance(s.get("diagram"), dict) else None
        if isinstance(code, dict):
            refs += [r for v in code.values() for r in (v if isinstance(v, list) else [v])]
        for ref in refs:
            path = _ref_file(ref)[0]
            if path:
                steps.setdefault(path, set()).add(i)
    def role(path: str, given: str) -> str:
        if given in ("logic", "tests", "docs"):
            return given
        name = path.rsplit("/", 1)[-1].lower()
        if re.search(r"(^test_|_test\.|\.test\.|\.spec\.|^tests?/|/tests?/)", name) or "/test" in path.lower():
            return "tests"
        return "docs" if name.endswith((".md", ".rst", ".txt")) else "logic"
    rows = [{"path": p, "change": targets.get(p, {}).get("change", "changed"), "role": role(p, targets.get(p, {}).get("role", "")),
             "steps": len(s), "symbols": len(targets.get(p, {}).get("symbols", {}))} for p, s in steps.items()]
    return sorted(rows, key=lambda r: (-r["steps"], r["path"]))


def plan_spec_checks(spec: dict, checkout: Path) -> tuple[list[str], dict[str, int]]:
    """Warnings about the files and symbols a spec names, checked against the
    checkout, and the line each existing symbol is defined on ("path::name").
    One `git grep` for all symbols; nothing else runs."""
    warnings, lines = [], {}
    targets = plan_targets(spec)
    for path, f in targets.items():
        exists = (checkout / path).exists()
        if f["change"] == "added" and exists:
            if f["listed"] or not f["symbols"]:  # +file.py::new_function in a file that exists is fine
                warnings.append(f"files: {path} is marked new, but it already exists")
        elif f["change"] != "added" and not exists:
            warnings.append(f"files: {path} does not exist in {checkout.name}; mark a new file with + or change \"added\"")
    wanted = {(p, s): ch for p, f in targets.items() if (checkout / p).is_file() for s, ch in f["symbols"].items()
              if re.fullmatch(r"[A-Za-z_$][\w$]*", s)}
    if wanted:
        names = "|".join(sorted({s for _, s in wanted}))
        try:
            r = subprocess.run(["git", "grep", "-n", "-w", "-E", "--untracked",
                                "-e", rf"(def|class|function|func|fn|const|let|var|type|interface|struct|enum)[[:space:]]+({names})",
                                "-e", rf"^({names})[[:space:]]*=", "--", *sorted({p for p, _ in wanted})],
                               cwd=checkout, capture_output=True, text=True, timeout=10)
            out = r.stdout if r.returncode in (0, 1) else None
        except (OSError, subprocess.SubprocessError):
            out = None
        if out is None:
            warnings.append("symbols: not checked (git grep failed in the checkout)")
        else:
            for line in out.splitlines():
                m = re.match(r"(.+?):(\d+):(.*)", line)
                if not m:
                    continue
                d = SPEC_DEF.search(m[3])
                name = d and (d[1] or d[2])
                if name and (m[1], name) in wanted:
                    lines.setdefault(f"{m[1]}::{name}", int(m[2]))
            for (p, s), ch in sorted(wanted.items()):
                found = f"{p}::{s}" in lines
                if ch == "added" and found:
                    warnings.append(f"symbols: {s} is marked new, but {p}:{lines[f'{p}::{s}']} already defines it")
                elif ch != "added" and not found:
                    warnings.append(f"symbols: {s} is not defined in {p}; mark a new one with + or \"added\"")
    return warnings[:MAX_SPEC_WARNINGS], lines


def plan_spec_diff(old: dict | None, new: dict | None) -> dict:
    """What changed in the picture between two versions. Nodes match by label,
    and a node that kept its id under a new label is renamed, not dropped and
    added. Pins match by id (else label); an answered question turns into a
    decision with the same id."""
    out = {"diagrams": {}, "pins": {}}
    if not (old and new):
        return out
    before, after = dict(_spec_diagrams(old)), dict(_spec_diagrams(new))
    for key in after.keys() | before.keys():
        a, b = before.get(key), after.get(key)
        if not (a and b):
            out["diagrams"][key] = {"added": [], "removed": [], "changed": [], "renamed": {}, "new": bool(b), "dropped": bool(a)}
            continue
        na, nb = mermaid_nodes(a.get("mermaid")), mermaid_nodes(b.get("mermaid"))
        la = {" ".join(v.split()).lower(): k for k, v in na.items()}
        lb = {" ".join(v.split()).lower(): k for k, v in nb.items()}
        gone = [k for lab, k in la.items() if lab not in lb]
        came = [k for lab, k in lb.items() if lab not in la]
        renamed = {k: na[k] for k in came if k in gone}  # same id, new label
        notes_a, notes_b = a.get("notes") or {}, b.get("notes") or {}
        note = lambda notes, nodes, nid: next((str(v) for k, v in notes.items() if _find_node(nodes, k) == nid), "") if isinstance(notes, dict) else ""
        cls = lambda src, nid: (re.search(rf"(?<![\w-]){re.escape(nid)}(?:\s*[\[\(\{{>]+[^\]\)\}}\n]*[\]\)\}}]+)?:::([\w-]+)", src or "") or [None, ""])[1]
        changed = [nb[k] for lab, k in lb.items() if lab in la and (
            note(notes_a, na, la[lab]) != note(notes_b, nb, k) or cls(a.get("mermaid"), la[lab]) != cls(b.get("mermaid"), k))]
        out["diagrams"][key] = {
            "added": [nb[k] for k in came if k not in renamed],
            "removed": [{"id": k, "label": na[k]} for k in gone if k not in renamed],
            "changed": changed + [nb[k] for k in renamed], "renamed": {nb[k]: was for k, was in renamed.items()},
            "redrawn": " ".join(str(a.get("mermaid")).split()) != " ".join(str(b.get("mermaid")).split()),
        }

    def pins(spec):
        got = {}
        for key, d in _spec_diagrams(spec):
            for p in d.get("pins") or []:
                if isinstance(p, dict):
                    got[str(p.get("id") or p.get("label") or "")] = p
        for s in spec.get("steps") or []:
            for p in (s.get("pins") or []) if isinstance(s, dict) else []:
                if isinstance(p, dict):
                    got[str(p.get("id") or p.get("label") or "")] = p
        return got
    pa, pb = pins(old), pins(new)
    rank = {"low": 1, "medium": 2, "high": 3}
    for pid in pa.keys() | pb.keys():
        a, b = pa.get(pid), pb.get(pid)
        if not a:
            out["pins"][pid] = "new"
        elif not b:
            out["pins"][pid] = "dropped"
        elif a.get("kind") == "question" and b.get("kind") != "question":
            out["pins"][pid] = "answered"
        elif a.get("level") and b.get("level") and a["level"] != b["level"]:
            out["pins"][pid] = f"{a['level']} → {b['level']}" if rank.get(b["level"], 0) < rank.get(a["level"], 0) else f"raised to {b['level']}"
        elif (a.get("label"), a.get("text"), a.get("node")) != (b.get("label"), b.get("text"), b.get("node")):
            out["pins"][pid] = "changed"
    return out


def _clean_anchor(raw) -> dict | None:
    """What a note on the picture is about: a node, a pin or a question."""
    if not isinstance(raw, dict) or raw.get("type") not in ("node", "pin", "question"):
        return None
    keep = {"node": ("diagram", "id", "label"), "pin": ("pin", "label"), "question": ("pin", "ask", "label")}[raw["type"]]
    out = {"type": raw["type"]}
    for k in keep:
        v = raw.get(k)
        if isinstance(v, int) and not isinstance(v, bool):
            out[k] = v
        elif isinstance(v, str) and v.strip():
            out[k] = " ".join(v.split())[:200]
    return out


def _clean_note(raw, n: int) -> dict:
    if not isinstance(raw, dict) or raw.get("kind") not in NOTE_KINDS:
        raise UserError(f"note {n}: kind must be one of {', '.join(NOTE_KINDS)}")
    note = {"n": n, "kind": raw["kind"], "quote": " ".join(str(raw.get("quote") or "").split())[:MAX_FIELD],
            "text": str(raw.get("text") or "").strip()[:MAX_FIELD]}
    if note["kind"] != "general" and not note["quote"]:
        raise UserError(f"note {n}: a {note['kind']} needs the text it is about")
    if note["kind"] != "remove" and not note["text"]:
        raise UserError(f"note {n}: the note is empty")
    anchor = _clean_anchor(raw.get("anchor"))
    if anchor and note["kind"] != "general":
        note["anchor"] = anchor
    return note


class Plans:
    """plans/P<n>/ in the data directory. Numbers continue after a delete,
    like feedback batches."""

    def __init__(self, root: Path):
        self.dir = root / "plans"
        self.archive = root / "archive"
        self._cache: dict[Path, tuple[int, dict]] = {}

    def names(self) -> list[str]:
        try:
            names = [p.name for p in self.dir.iterdir() if PLAN_RE.fullmatch(p.name)]
        except OSError:
            return []
        return sorted(names, key=lambda n: int(n[1:]))

    def read(self, folder: Path) -> dict:
        plan = json.loads((folder / "plan.json").read_text())
        if not (isinstance(plan, dict) and ID_RE.fullmatch(str(plan.get("id", ""))) and isinstance(plan.get("versions"), list)):
            raise ValueError(f"{folder / 'plan.json'} is not a plan")
        plan["reviews"] = [r for r in plan.get("reviews") or [] if isinstance(r, dict) and r.get("decision") in PLAN_DECISIONS]
        return plan

    def text(self, folder: Path, v: int) -> str:
        return (folder / f"v{v}.md").read_text(errors="replace")

    def _plans(self):
        """(folder, plan) for every readable plan, cached by mtime."""
        seen = set()
        for name in self.names():
            folder = self.dir / name
            try:
                mtime = (folder / "plan.json").stat().st_mtime_ns
            except OSError:
                continue
            seen.add(folder)
            cached = self._cache.get(folder)
            if not cached or cached[0] != mtime:
                try:
                    cached = (mtime, self.read(folder))
                except (OSError, ValueError, TypeError, AttributeError):
                    continue
                self._cache[folder] = cached
            yield folder, cached[1]
        for folder in list(self._cache):
            if folder not in seen:
                del self._cache[folder]

    def folder(self, ref: str, here: Path | None = None) -> Path:
        """plans/P<n>/ for "P7", "7", "latest" (from the checkout `here`
        first), or the path of a plan's folder."""
        if "/" in ref:
            p = Path(ref).expanduser()
            p = p.parent if p.name == "plan.json" else p
            if (p / "plan.json").is_file():
                return p
            raise UserError(f"no plan at {ref}")
        names = self.names()
        if is_latest(ref) and names:
            plans = sorted(self._plans(), key=lambda fp: fp[1].get("updated_at", ""))
            mine = [f for f, p in plans if here and Path(str(p.get("context", {}).get("toplevel") or "/nonexistent")) == here]
            return (mine or [f for f, _ in plans])[-1]
        key = ref.strip().upper()
        key = key if key.startswith("P") else "P" + key
        if key in names and (self.dir / key / "plan.json").is_file():
            return self.dir / key
        raise UserError(f"no plan {ref.strip()} (current: {', '.join(names) or 'none yet'})")

    def _match(self, source: dict, context: dict, session: str) -> Path | None:
        """The plan a new version belongs to: the same file in the same
        checkout, or the same plan-mode session."""
        for folder, plan in reversed(list(self._plans())):
            src = plan.get("source") or {}
            if source["kind"] == "file" and src.get("kind") == "file" and src.get("path") == source["path"] \
                    and (plan.get("context") or {}).get("toplevel") == context.get("toplevel"):
                return folder
            if source["kind"] == "plan-mode" and session and plan.get("session") == session:
                return folder
        return None

    def publish(self, text: str, source: dict, context: dict, agent: str = "", title: str = "",
                gate: bool = False, label: str = "", session: str = "") -> tuple[Path, dict]:
        """Store text as the next version of its plan (see _match, or the plan
        `label`), or as v1 of a new P<n>. Returns (folder, plan)."""
        if not text.strip():
            raise UserError("the plan is empty")
        if len(text.encode()) > MAX_PLAN:
            raise UserError(f"the plan is larger than {MAX_PLAN // 1024} KB")
        sha = hashlib.sha256(text.encode()).hexdigest()[:16]
        with _plan_lock(self.dir / ".lock"):
            folder = self.folder(label) if label else self._match(source, context, session)
            if folder:
                with _plan_lock(folder / ".lock"):
                    plan = self.read(folder)
                    last = plan["versions"][-1] if plan["versions"] else {}
                    if last.get("sha") == sha:
                        raise UserError(f"{plan['label']} v{last['v']} already has this text; revise it before publishing again")
                    v = len(plan["versions"]) + 1
                    write_atomic(folder / f"v{v}.md", text.encode())
                    plan["versions"].append({"v": v, "at": now_iso(), "sha": sha, **_spec_entry(text, context)})
                    plan["title"] = title or plan_title(text, plan.get("title") or "")
                    plan["gate"] = bool(plan.get("gate")) or gate
                    plan["updated_at"] = now_iso()
                    if agent:
                        plan["agent"] = agent
                    write_json(folder / "plan.json", plan)
                    return folder, plan
            n = self._next()
            folder = self.dir / f"P{n}"
            if folder.exists():
                shutil.rmtree(folder)
            folder.mkdir(parents=True)
            write_atomic(folder / "v1.md", text.encode())
            at = now_iso()
            plan = {
                "id": new_id(), "label": f"P{n}", "title": title or plan_title(text, source.get("name") or ""),
                "source": source, "context": context, "agent": agent, "session": session, "gate": gate,
                "created_at": at, "updated_at": at, "versions": [{"v": 1, "at": at, "sha": sha, **_spec_entry(text, context)}], "reviews": [],
            }
            write_json(folder / "plan.json", plan)
            (self.dir / ".next").write_text(str(n + 1))
            return folder, plan

    def decide(self, folder: Path, v: int, decision: str, notes: list) -> dict:
        """Record the user's decision on version v (the newest) with their
        numbered notes. Returns the review."""
        if decision not in PLAN_DECISIONS:
            raise UserError("the decision is changes or approved")
        if not isinstance(notes, list) or len(notes) > MAX_PLAN_NOTES:
            raise UserError(f"expected at most {MAX_PLAN_NOTES} notes")
        notes = [_clean_note(raw, i) for i, raw in enumerate(notes, 1)]
        if decision == "changes" and not notes:
            raise UserError("say what to change: add a note before requesting changes")
        with _plan_lock(folder / ".lock"):
            plan = self.read(folder)
            if v != len(plan["versions"]):
                raise UserError(f"{plan['label']} has a newer version, v{len(plan['versions'])}; review that one")
            if plan_review(plan, v):
                raise UserError(f"{plan['label']} v{v} is decided already")
            review = {"v": v, "decision": decision, "at": now_iso(), "notes": notes}
            plan["reviews"].append(review)
            plan["updated_at"] = review["at"]
            write_json(folder / "plan.json", plan)
            return review

    def _next(self) -> int:
        try:
            return int((self.dir / ".next").read_text())
        except (OSError, ValueError):
            return max((int(x[1:]) for x in self.names()), default=0) + 1

    def clear(self) -> tuple[int, int]:
        """Move every plan to archive/<stamp>/plans/. Numbers keep counting,
        so a prompt that names an old plan's folder never reaches a newer one.
        Returns (plans moved, the next plan's number)."""
        with _plan_lock(self.dir / ".lock"):
            names, n = self.names(), self._next()
            if names:
                dest = self.archive / datetime.now().strftime("%Y%m%d-%H%M%S-%f") / "plans"
                dest.mkdir(parents=True)
                for name in names:
                    shutil.move(str(self.dir / name), str(dest / name))
            (self.dir / ".next").write_text(str(n))
            self._cache.clear()
            return len(names), n

    def prune(self, older_than: float, dry_run: bool = False) -> list[dict]:
        """Delete approved plans unchanged for older_than seconds; plans that
        wait for the user or the agent stay. Returns their summaries."""
        cutoff = time.time() - older_than
        old = [(f, p) for f, p in self._plans() if plan_status(p) == "approved"
               and epoch_ms(p.get("updated_at") or p["created_at"]) / 1000 < cutoff]
        gone = [self.summary(f, p) for f, p in old]
        if not dry_run:
            with _plan_lock(self.dir / ".lock"):
                for folder, _ in old:
                    shutil.rmtree(folder, ignore_errors=True)
        return gone

    def save_thumb(self, folder: Path, v: int, data: bytes) -> dict:
        """Version v's picture as a PNG, drawn by the plan page, for the card
        in the Plans tab. Listed in plan.json, so the tab sees it arrive."""
        if not data.startswith(PNG_MAGIC):
            raise UserError("a plan's thumbnail is a PNG")
        if len(data) > MAX_PLAN_THUMB:
            raise UserError(f"a plan's thumbnail is at most {MAX_PLAN_THUMB // 1024} KB")
        with _plan_lock(folder / ".lock"):
            plan = self.read(folder)
            if not 1 <= v <= len(plan["versions"]):
                raise UserError(f"{plan['label']} has no v{v}")
            write_atomic(folder / f"thumb-v{v}.png", data)
            plan["thumbs"] = sorted({*(plan.get("thumbs") or []), v})
            write_json(folder / "plan.json", plan)
            return plan

    def update(self, folder: Path, **fields) -> dict:
        """Set top-level fields of plan.json (gate, hook) under the lock."""
        with _plan_lock(folder / ".lock"):
            plan = self.read(folder)
            plan.update(fields)
            write_json(folder / "plan.json", plan)
            return plan

    def summary(self, folder: Path, plan: dict) -> dict:
        """What the Plans tab needs; the review page reads /api/plans/P<n>."""
        ctx = plan.get("context") if isinstance(plan.get("context"), dict) else {}
        src = plan.get("source") if isinstance(plan.get("source"), dict) else {}
        n = len(plan["versions"])
        try:
            text = self.text(folder, n)
        except OSError:
            text = ""
        body = plan_split(text)[0]
        excerpt = next((ln.strip() for ln in body.splitlines()
                        if ln.strip() and not ln.lstrip().startswith(("#", "```", "|", "---"))), "")
        spec = plan_spec(text)[0] if "```whiteboard" in text else None
        latest = plan_review(plan, n - 1) if n > 1 else None
        return {
            "id": plan["id"], "label": plan["label"], "n": int(plan["label"][1:]), "title": str(plan.get("title") or ""),
            "status": plan_status(plan), "v": n,
            "decisions": [(plan_review(plan, k) or {}).get("decision", "waiting") for k in range(1, n + 1)],
            "notes_before": len(latest["notes"]) if latest else 0,
            "source": str(src.get("kind") or "file"), "source_name": str(src.get("name") or ""),
            "gate": bool(plan.get("gate")), "agent": str(plan.get("agent") or ""),
            "hook": plan_hook_waiting(plan),
            "project": str(ctx.get("project") or ""), "worktree": str(ctx.get("worktree") or ""),
            "branch": str(ctx.get("branch") or ""), "toplevel": str(ctx.get("toplevel") or ""),
            "excerpt": re.sub(r"`|\*\*", "", re.sub(r"^([-*+]|\d+\.)\s+", "", excerpt))[:240],
            "created_at": plan.get("created_at", ""), "t": epoch_ms(plan.get("updated_at") or plan["created_at"]),
            "path": str(folder), "url": f"/plan/{plan['label']}", "picture": _card_picture(spec),
            "thumb": f"/api/plans/{plan['label']}/thumb/{n}" if spec and n in (plan.get("thumbs") or []) else "",
        }

    def summaries(self):
        """(folder, mtime, summary) per plan, for the snapshot."""
        for folder, plan in self._plans():
            yield folder, self._cache[folder][0], self.summary(folder, plan)

    def full(self, folder: Path) -> dict:
        """The plan with every version's text, for the review page."""
        plan = self.read(folder)
        out = {**self.summary(folder, plan), "reviews": plan["reviews"], "versions": []}
        prev = None
        for ver in plan["versions"]:
            try:
                text = self.text(folder, ver["v"])
            except OSError:
                text = ""
            spec, warnings = plan_spec(text)
            body, src = plan_split(text)
            out["versions"].append({
                **{k: v for k, v in ver.items() if k not in ("checks",)}, "text": body, "spec": spec,
                "warnings": warnings + (ver.get("checks") or [] if spec else []), "has_block": src is not None,
                "footprint": plan_footprint(spec) if spec else [], "diff": plan_spec_diff(prev, spec) if prev and spec else None,
                "thumb": ver["v"] in (plan.get("thumbs") or []),
            })
            prev = spec
        return out


def _spec_entry(text: str, context: dict) -> dict:
    """What a version stores about its picture at publish time: the warnings
    that need the checkout (files, symbols) and the symbols' lines."""
    if "```whiteboard" not in text:
        return {}
    spec, _ = plan_spec(text)
    top = Path(str(context.get("toplevel") or ""))
    if not spec or not str(top) or not top.is_dir():
        return {}
    checks, lines = plan_spec_checks(spec, top)
    return {"checks": checks, "lines": lines}


def _card_picture(spec: dict | None) -> dict | None:
    """What a Plans-tab card says about a plan's picture."""
    if not spec:
        return None
    pins = [p for _, d in _spec_diagrams(spec) for p in d.get("pins") or [] if isinstance(p, dict)]
    pins += [p for s in spec.get("steps") or [] if isinstance(s, dict) for p in s.get("pins") or [] if isinstance(p, dict)]
    risks = [p for p in pins if p.get("kind") == "risk"]
    top = max((p.get("level") for p in risks), key=lambda x: {"low": 1, "medium": 2, "high": 3}.get(x, 0), default="")
    return {"goal": str(spec.get("goal") or "")[:240], "questions": sum(p.get("kind") == "question" for p in pins),
            "risks": len(risks), "top_risk": top or "", "steps": len(spec.get("steps") or []), "files": len(plan_targets(spec))}


def plan_prompt(plan: dict, folder: Path, decision: str) -> str:
    """What reaches the agent when the user decides on a plan."""
    v = len(plan["versions"])
    if decision == "changes":
        return f"Use the inbox-plan skill and address the notes on plan {plan['label']} ({folder})"
    review = plan_review(plan, v) or {}
    tail = " Read my notes on it first." if review.get("notes") else ""
    return f"Use the inbox-plan skill: plan {plan['label']} v{v} is approved ({folder}). Go ahead.{tail}"


def _note_where(note: dict) -> str:
    """Where a note on the picture sits, for the agent: the whiteboard
    block's node, pin or question it is about."""
    a = note.get("anchor") or {}
    if a.get("type") == "node":
        return f" (node {a.get('id') or '?'} in the {a.get('diagram') or '?'} diagram of the whiteboard block)"
    if a.get("type") == "pin":
        return f" (pin {a.get('pin') or '?'} in the whiteboard block)"
    if a.get("type") == "question" and a.get("pin"):
        return f" (question pin {a['pin']} in the whiteboard block)"
    return ""


def _note_lines(notes: list) -> list[str]:
    out = []
    for note in notes:
        what = {"comment": f"Comment on “{note['quote']}”", "remove": f"Remove “{note['quote']}”",
                "answer": f"Answer to “{note['quote']}”", "general": "On the whole plan"}[note["kind"]] + _note_where(note)
        out.append(f"{note['n']}. {what}")
        if note["text"]:
            out += ["   " + line for line in _quote(note["text"])]
    return out


def plan_notes_text(plan: dict, v: int) -> str:
    review = plan_review(plan, v)
    return "\n".join(_note_lines(review["notes"])) if review else ""


def plan_markdown(folder: Path, plan: dict, here: Path | None = None) -> str:
    """A plan's state and the user's notes, for the agent."""
    v, status = len(plan["versions"]), plan_status(plan)
    src, ctx = plan.get("source") or {}, plan.get("context") or {}
    where = (ctx.get("project") or "") + (f" › {ctx['worktree']}" if ctx.get("worktree") else "")
    out = [f"# Plan {plan['label']}: {plan.get('title') or ''}", ""]
    name = src.get("name") or ""
    kind = {"message": "the agent's message", "plan-mode": "plan mode (ExitPlanMode)"}.get(src.get("kind"), "file")
    out.append(f"Source: {kind}" + (f" {name}" if kind == "file" and name else "")
               + (f" · checkout {ctx['toplevel']}" if ctx.get("toplevel") else "") + (f" ({where})" if where else ""))
    state = {"waiting": "waiting for the user's review", "changes": "changes requested", "approved": "approved"}[status]
    out.append(f"Version: v{v} · {state}" + (" · edits in the checkout are held until it is approved (gate)" if plan.get("gate") and status != "approved" else ""))
    out.append(f"Text of v{v}: {folder / f'v{v}.md'}")
    if here and ctx.get("toplevel") and Path(ctx["toplevel"]) != here:
        out += ["", f"Heads up: this plan belongs to {ctx['toplevel']}, not the checkout you are in ({here})."]
    review = plan_review(plan, v)
    if review:
        label = "Changes requested" if review["decision"] == "changes" else "Approved"
        out += ["", f"## {label} on v{v} · {review['at']}", ""]
        out += _note_lines(review["notes"]) or ["No notes."]
    earlier = [r for r in plan["reviews"] if r["v"] < v]
    if earlier:
        out += ["", "Earlier: " + "; ".join(f"v{r['v']} {'changes requested' if r['decision'] == 'changes' else 'approved'} ({len(r['notes'])} notes)" for r in earlier)]
    out += ["", "## What to do", ""]
    again = {"file": f"`screenshot-inbox plan {src.get('path') or name}`",
             "message": f"`screenshot-inbox plan - --plan {plan['label']}` with the revised text on stdin",
             "plan-mode": "ExitPlanMode"}.get(src.get("kind"), f"`screenshot-inbox plan {name}`")
    if status == "changes":
        out.append(f"Revise the plan to address every note, then publish it again with {again}. "
                   "Do not publish it unchanged, and keep the title. Turn each answered question into a decision. "
                   + ("Update the whiteboard block too: keep each pin's id, make an answered question a decision pin with "
                      "the same id, and keep a node's Mermaid id if you rename it. " if _has_block(folder, v) else "")
                   + "Do not start on the work until the user approves.")
    elif status == "approved":
        out.append("The user approved this version. Go ahead with it" + (", and take the notes above into account." if review and review["notes"] else "."))
    else:
        out.append("Wait for the user's review: their notes or approval reach you as a new turn. Do not start on the work yet.")
    return "\n".join(out) + "\n"


def _has_block(folder: Path, v: int) -> bool:
    try:
        return plan_split((folder / f"v{v}.md").read_text(errors="replace"))[1] is not None
    except OSError:
        return False

def plan_context(cwd: Path) -> dict:
    ctx = git_context(cwd)
    top = checkout_of(cwd)
    return {"project": ctx.get("project") or top.name, "worktree": ctx.get("worktree", ""),
            "branch": ctx.get("branch", ""), "toplevel": str(top)}


def plan_guard(event: dict, plans: Plans) -> str | None:
    """Why an Edit or Write must wait (a gated plan from this checkout is not
    approved yet), or None to let it through."""
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    target = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
    cwd = Path(str(event.get("cwd") or os.getcwd()))
    top = checkout_of(cwd)
    if target:
        path = Path(target) if os.path.isabs(target) else cwd / target
        path = path.resolve()
        if path != top and not path.is_relative_to(top):
            return None
    else:
        path = None
    for folder, plan in plans._plans():
        if not plan.get("gate") or plan_status(plan) == "approved":
            continue
        if (plan.get("context") or {}).get("toplevel") != str(top):
            continue
        src = plan.get("source") or {}
        if path and src.get("path") and Path(src["path"]).resolve() == path:
            continue
        state = "waiting for the user's review" if plan_status(plan) == "waiting" else "not approved yet (changes requested)"
        return (f"Plan {plan['label']} ({plan.get('title') or ''}) is {state} in the Screenshot Inbox, and edits in this "
                f"checkout are held until it is approved. Reading and searching are fine"
                + (f", and so is editing the plan file {src.get('name')}" if src.get("path") else "")
                + f". See it with: screenshot-inbox plan {plan['label']}. The user can lift the hold from the plan's page, "
                f"or with: screenshot-inbox plan {plan['label']} --release")
    return None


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

    def set_pin(self, folder: Path, n: int, status: str | None, reply: str | None) -> dict:
        """Record the agent's status and reply for pin n; returns its entry."""
        meta, current = self.read_feedback(folder)
        numbers = [pin_number(p, i) for i, p in enumerate(meta["pins"]) if isinstance(p, dict)]
        if n not in numbers:
            have = ", ".join(map(str, numbers)) or "none"
            raise UserError(f"{meta['label']} has no pin {n} (pins: {have})")
        with self.lock:
            entry = dict(current["pins"].get(str(n)) or {})
            if status:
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
        or "not fixed" on a done pin) and open the pin again."""
        text = text.strip()[:MAX_REPLY]
        if not text:
            raise UserError("the answer is empty")
        meta, current = self.read_feedback(folder)
        numbers = [pin_number(p, i) for i, p in enumerate(meta["pins"]) if isinstance(p, dict)]
        if n not in numbers:
            raise UserError(f"{meta['label']} has no pin {n}")
        with self.lock:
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
    check_host = bind_host in LOOPBACK or bind_host.startswith("127.")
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
            return name in LOOPBACK or name.startswith("127.")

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
                return self._static(WEB / name, WEB_FILES[name])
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


class _HTTPError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def server_running(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            return True
    except OSError:
        return False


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


def _quote(text: str) -> list[str]:
    return [f"> {line}" if line else ">" for line in text.strip().splitlines()] or ["> (no note)"]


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
    if meta.get("note"):
        out += ["", "Overall note:", "", *_quote(str(meta["note"]))]

    shapes = [s for s in meta.get("shapes") or [] if isinstance(s, dict)]
    pins = [p for p in meta.get("pins") or [] if isinstance(p, dict)]
    open_pins = 0
    for i, pin in enumerate(pins):
        n = pin_number(pin, i)
        st = states.get(str(n)) if isinstance(states.get(str(n)), dict) else {}
        state = st.get("status") if st.get("status") in PIN_STATUSES else "open"
        open_pins += state != "done"
        out += ["", f"## Pin {n} · {state}", "", *_quote(str(pin.get("note") or "")), ""]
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
            out.append(line)

    out += ["", "---", ""]
    if not pins:
        out.append("No pins in this batch; the drawings and note above are the feedback.")
    elif open_pins:
        out.append(
            f"For each pin that is not done: open its Source, make the change, then record it with "
            f"`screenshot-inbox feedback {label} --pin N --status done --reply \"what you changed\"` "
            f"(or `--status question --reply \"your question\"`). The user sees the replies next to the pins in the page."
        )
    else:
        out.append("Every pin is done.")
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
        for i in items:
            pins = len(i["pins"])
            left = sum(p["status"] != "done" for p in i["pins"])
            count = f"{pins} pin{'s' if pins != 1 else ''}" + (f", {left} open" if pins and left else ", done" if pins else "")
            page = re.sub(r"^https?://", "", i["url"])
            where = ", ".join(filter(None, [i["project"] + (f" › {i['worktree']}" if i["worktree"] else ""), "this checkout" if i["here"] else ""]))
            print(f"{i['label']:<4} {ago(now - i['t'] / 1000):<9} {count:<16} {page}" + (f"  ({where})" if where else ""))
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


# ------------------------------------------------------------------- plans


def plans_get(handler, path: str, plans: Plans) -> None:
    """/plan/P<n> is the review page; /api/plans/P<n> its data."""
    t = re.fullmatch(r"/api/plans/(P[1-9][0-9]{0,5})/thumb/([1-9][0-9]{0,4})", path)
    if t:
        f = plans.dir / t[1] / f"thumb-v{t[2]}.png"
        if not f.is_file():
            raise _HTTPError(404, "no such thumbnail")
        return handler._send(200, f.read_bytes(), "image/png", {"Cache-Control": "no-cache"})
    m = re.fullmatch(r"/(plan|api/plans)/(P[1-9][0-9]{0,5})", path)
    if path in ("/plan", "/plan/"):
        handler.send_response(302)
        handler.send_header("Location", "/#p")
        handler.send_header("Content-Length", "0")
        handler.end_headers()
        return
    if not m or not (plans.dir / m[2] / "plan.json").is_file():
        raise _HTTPError(404, "no such plan")
    try:
        data = plans.full(plans.dir / m[2])
    except (OSError, ValueError) as e:
        raise _HTTPError(500, f"cannot read {m[2]}: {e}")
    if m[1] == "api/plans":
        return handler._json(200, data)
    boot = json.dumps({"plan": data, "port": handler.server.server_address[1]}, separators=(",", ":"), ensure_ascii=False)
    body = read_page("plan").replace("null/*__PLAN__*/", boot.replace("</", "<\\/"))
    handler._send(200, body.encode(), "text/html; charset=utf-8", {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


def plans_post(handler, path: str, plans: Plans, deliver) -> None:
    """The user's decision on a plan, or lifting its edit guard. Same origin
    only: not in CORS_PATHS, so no other page can add the write header."""
    if path == "/api/plans/clear":
        cleared, n = plans.clear()
        return handler._json(200, {"cleared": cleared, "next": f"P{n}"})
    m = re.fullmatch(r"/api/plans/(P[1-9][0-9]{0,5})/(decide|gate|thumb)", path)
    if not m or not (plans.dir / m[1] / "plan.json").is_file():
        raise _HTTPError(404, "no such plan")
    folder = plans.dir / m[1]
    if m[2] == "thumb":
        v = parse_qs(urlsplit(handler.path).query).get("v", [""])[0]
        if not v.isdigit():
            raise _HTTPError(400, "expected ?v=N, the version the thumbnail shows")
        plans.save_thumb(folder, int(v), handler._body(1024 * 1024))
        return handler._json(200, {"thumb": f"/api/plans/{m[1]}/thumb/{int(v)}"})
    try:
        body = json.loads(handler._body(MAX_PLAN))
        if not isinstance(body, dict):
            raise TypeError
    except (ValueError, TypeError):
        raise _HTTPError(400, "expected a JSON object")
    if m[2] == "gate":
        plan = plans.update(folder, gate=bool(body.get("gate")))
        return handler._json(200, plans.summary(folder, plan))
    if type(body.get("v")) is not int:
        raise _HTTPError(400, 'expected JSON {"v": N, "decision": "changes" | "approved", "notes": [...]}')
    review = plans.decide(folder, body["v"], str(body.get("decision") or ""), body.get("notes") or [])
    plan = plans.read(folder)
    out = {"review": review, "plan": plans.summary(folder, plan), "prompt": plan_prompt(plan, folder, review["decision"])}
    # A plan-mode hook still waiting gets the decision as its answer; approval
    # carries no message there, so notes on it still go as a new turn.
    out["via"] = "hook" if plan_hook_waiting(plan) else "turn"
    if out["via"] == "hook" and not (review["decision"] == "approved" and review["notes"]):
        return handler._json(200, out)
    if deliver:
        ctx = plan.get("context") or {}
        out["delivery"] = d = deliver({"toplevel": ctx.get("toplevel") or ""}, prompt=out["prompt"])
        print(f"  {plan['label']} v{review['v']} {review['decision']} " + (f"handed to the agent in {d['worktree']}" if d["sent"] else f"not handed to an agent: {d['reason']}"), flush=True)
    return handler._json(200, out)


def _is_plan_ref(target: str) -> bool:
    return bool(re.fullmatch(r"(?i)p?[1-9][0-9]{0,5}", target.strip())) or is_latest(target) \
        or ("/" in target and (Path(target).expanduser() / "plan.json").is_file())


def cmd_plan(args) -> None:
    here = checkout_of(Path.cwd())
    if args.target == "list":
        plans = Plans(data_dir())
        items = sorted((plans.summary(f, p) for f, p in plans._plans()), key=lambda i: i["t"], reverse=True)
        for i in items:
            i["here"] = i["toplevel"] == str(here)
        total = len(items)
        if args.here:
            items = [i for i in items if i["here"]]
        if args.json:
            print(json.dumps(items, indent=2, ensure_ascii=False))
            return
        if not items:
            print("No plans yet. Publish one with: screenshot-inbox plan FILE" if not total else f"No plans from this checkout ({here}); `plan list` shows all {total}.")
            return
        now = time.time()
        for i in items:
            state = {"waiting": "waiting for review", "changes": "changes requested", "approved": "approved"}[i["status"]]
            where = ", ".join(filter(None, [i["project"] + (f" › {i['worktree']}" if i["worktree"] else ""), "this checkout" if i["here"] else ""]))
            print(f"{i['label']:<4} {ago(now - i['t'] / 1000):<9} v{i['v']:<3} {state:<18} {i['title']}" + (f"  ({where})" if where else ""))
        return
    if args.target == "clear":
        plans = Plans(data_dir())
        cleared, n = plans.clear()
        print(f"Moved {cleared} plan{'s' if cleared != 1 else ''} to {plans.archive}/<stamp>/plans/; the next plan is P{n}.")
        return
    if args.target != "-" and _is_plan_ref(args.target):
        if args.gate or args.title or args.plan:
            raise UserError("--gate, --title and --plan go with publishing a file (or - for stdin)")
        plans = Plans(data_dir())
        folder = plans.folder(args.target, here)
        if args.release:
            plan = plans.update(folder, gate=False)
            print(f"{plan['label']}: edits are no longer held")
            return
        plan = plans.read(folder)
        if args.json:
            print(json.dumps(plans.full(folder), indent=2, ensure_ascii=False))
            return
        print(plan_markdown(folder, plan, here), end="")
        return
    if args.release:
        raise UserError("--release takes a plan, e.g. `plan P7 --release`")
    if args.target == "-":
        text = sys.stdin.read()
        source = {"kind": "message", "path": "", "name": "message"}
        ctx = plan_context(Path.cwd())
    else:
        p = Path(args.target).expanduser()
        try:
            text = p.read_text()
        except (OSError, UnicodeDecodeError) as e:
            raise UserError(f"{args.target}: {getattr(e, 'strerror', None) or e}") from e
        p = p.resolve()
        ctx = plan_context(p.parent)
        top = Path(ctx["toplevel"])
        source = {"kind": "file", "path": str(p), "name": str(p.relative_to(top)) if p.is_relative_to(top) else p.name}
    plans = Plans(ensure_root(data_dir()))
    folder, plan = plans.publish(text, source, ctx, agent=args.agent if args.agent is not None else detect_agent(),
                                 title=" ".join((args.title or "").split()), gate=args.gate, label=args.plan or "")
    v, port = len(plan["versions"]), default_port()
    link = f"http://localhost:{port}/plan/{plan['label']}"
    if args.json:
        print(json.dumps({"link": link, **plans.summary(folder, plan)}, indent=2, ensure_ascii=False))
        return
    print(f"Plan {plan['label']} v{v} is up for review: {link}")
    if "```whiteboard" in text:
        spec, warnings = plan_spec(text)
        warnings += (plan["versions"][-1].get("checks") or []) if spec else []
        print(("The page draws its picture from the whiteboard block" if spec else "The page shows the text only")
              + (f"; {len(warnings)} warning{'s' if len(warnings) != 1 else ''}, also shown on the page (fix one only if it is quick):" if warnings else "."))
        for w in warnings[:10]:
            print(f"  - {w}")
    print("The user's notes or approval reach you as a new turn (through workmux; otherwise the user pastes the prompt). "
          "End your turn now and do not start on the work.")
    if plan.get("gate"):
        print(f"Edits in this checkout are held until {plan['label']} is approved (if the plan-guard hook is installed).")
    if not server_running(port):
        print("  (the viewer is not running; start it with: screenshot-inbox)")


def cmd_plan_guard(args) -> None:
    """PreToolUse hook on Edit|Write|MultiEdit|NotebookEdit. A broken or
    unreadable event never blocks: the guard is opt-in help, not a lock."""
    try:
        event = json.loads(sys.stdin.read() or "{}")
        if not isinstance(event, dict) or event.get("tool_name") not in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            return
        reason = plan_guard(event, Plans(data_dir()))
    except (OSError, ValueError, TypeError):
        return
    if reason:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": reason}}))


def plan_hook_answer(plan: dict, v: int, tool_input: dict) -> dict:
    """The PermissionRequest decision for a decided version v."""
    review = plan_review(plan, v) or {}
    if review.get("decision") == "approved":
        decision = {"behavior": "allow", "updatedInput": tool_input}
    else:
        decision = {"behavior": "deny", "message": (
            f"Plan {plan['label']} v{v} was not approved. Revise it to address every note below, then call "
            "ExitPlanMode again. Do not resubmit it unchanged, and keep the title. Turn each answered question into a decision.\n\n"
            + plan_notes_text(plan, v) + f"\n\nThe notes with the plan as you sent it: screenshot-inbox plan {plan['label']}")}
    return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}


def cmd_plan_hook(args) -> None:
    """PermissionRequest hook on ExitPlanMode: the plan goes up for review and
    the user's decision becomes the answer. With no inbox running, or no
    decision in time, it prints nothing, so Claude Code asks as usual."""
    try:
        event = json.loads(sys.stdin.read() or "{}")
        tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
        text = str(tool_input.get("plan") or "")
    except (OSError, ValueError, AttributeError):
        return
    port = default_port()
    if not text.strip() or not server_running(port):
        return
    plans = Plans(ensure_root(data_dir()))
    source, session = {"kind": "plan-mode", "path": "", "name": "ExitPlanMode"}, str(event.get("session_id") or "")
    ctx = plan_context(Path(str(event.get("cwd") or os.getcwd())))
    try:
        folder, plan = plans.publish(text, source, ctx, agent="claude", session=session)
    except UserError:
        # The same text again: answer from its decision, or wait on it.
        folder = plans._match(source, ctx, session)
        if not folder:
            return
        plan = plans.read(folder)
        if plan["versions"][-1].get("sha") != hashlib.sha256(text.encode()).hexdigest()[:16]:
            return
    v = len(plan["versions"])
    if plan_review(plan, v):
        print(json.dumps(plan_hook_answer(plan, v, tool_input)))
        return
    plans.update(folder, hook={"pid": os.getpid(), "v": v})
    print(f"Plan {plan['label']} v{v} is waiting for review: http://localhost:{port}/plan/{plan['label']}", file=sys.stderr, flush=True)
    deadline = time.time() + args.timeout
    try:
        while time.time() < deadline:
            time.sleep(args.poll)
            plan = plans.read(folder)
            if len(plan["versions"]) != v:
                return
            if plan_review(plan, v):
                print(json.dumps(plan_hook_answer(plan, v, tool_input)))
                return
    finally:
        with contextlib.suppress(OSError, ValueError):
            if (plans.read(folder).get("hook") or {}).get("pid") == os.getpid():
                plans.update(folder, hook=None)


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
    p.add_argument("--status", choices=PIN_STATUSES, help="mark the pin open, done or question")
    p.add_argument("--reply", help="what you did, or your question; the user sees it next to the pin")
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
