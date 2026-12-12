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
                body = PAGE.replace("null/*__BOOT__*/", json.dumps(boot, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/"))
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
                return self._annotate_js()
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

        def _annotate_js(self):
            try:
                st = ANNOTATE_JS.stat()
            except OSError:
                raise _HTTPError(404, f"{ANNOTATE_JS} is missing")
            etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.end_headers()
                return
            self._send(200, ANNOTATE_JS.read_bytes(), "text/javascript; charset=utf-8", {"ETag": etag, "Cache-Control": "no-cache"})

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
    body = PLAN_PAGE.replace("null/*__PLAN__*/", boot.replace("</", "<\\/"))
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


# -------------------------------------------------------------------- page

PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Screenshot Inbox</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect x='3' y='6' width='26' height='20' rx='5' fill='none' stroke='%2361afef' stroke-width='2.5'/%3E%3Ccircle cx='16' cy='16' r='4' fill='%2361afef'/%3E%3C/svg%3E">
<style>
:root{
  color-scheme:dark;
  /* One Dark */
  --bg:#282c34;--bg2:#2c313a;--raise:#21252b;--raise2:#1d2026;--hi:#3a3f4b;
  --line:#21252b;--line2:#3b4048;
  --text:#dcdfe4;--dim:#abb2bf;--faint:#959ba6;--ghost:#5c6370;
  --accent:#61afef;--accent-soft:rgba(97,175,239,.18);
  --mock:#e5c07b;--mock-soft:rgba(229,192,123,.14);
  --live:#98c379;--live-soft:rgba(152,195,121,.14);
  --danger:#e06c75;
  --card:#343a46;--card-hi:#3b4250;--line3:#4b5263;--paste-hi:#2f343e;
  --glass:rgba(33,37,43,.85);--glass2:rgba(44,49,58,.9);--panel:#353b45;
  --scrim:rgba(33,37,43,.97);--scrim2:rgba(33,37,43,.75);--shadow:0 18px 50px rgba(0,0,0,.45);
  /* worktree pills: text and ring lightness */
  --pill-l:77%;--pill-ring:72%;
  --ease:cubic-bezier(.2,.75,.25,1);
  --font:ui-sans-serif,-apple-system,BlinkMacSystemFont,"Segoe UI Variable Text","Segoe UI",Inter,Roboto,"Helvetica Neue",Arial,sans-serif;
  --mono:ui-monospace,"SF Mono",SFMono-Regular,Menlo,"JetBrains Mono",Consolas,monospace;
}
@media (prefers-color-scheme:light){:root{
  color-scheme:light;
  /* One Light */
  --bg:#f6f7f9;--bg2:#fff;--raise:#eceef2;--raise2:#e4e7ec;--hi:#fff;
  --line:#e3e5ea;--line2:#d0d4db;--line3:#b9bec7;
  --text:#24292f;--dim:#454b57;--faint:#5f6572;--ghost:#9aa0aa;
  --accent:#2563c9;--accent-soft:rgba(37,99,201,.14);
  --mock:#8a5d00;--mock-soft:rgba(138,93,0,.12);
  --live:#2b7130;--live-soft:rgba(43,113,48,.12);
  --danger:#c0313c;
  --card:#fff;--card-hi:#f3f5f8;--paste-hi:#fbfbfc;
  --glass:rgba(255,255,255,.88);--glass2:rgba(255,255,255,.92);--panel:#fff;
  --scrim:rgba(246,247,249,.985);--scrim2:rgba(246,247,249,.75);--shadow:0 12px 32px rgba(20,30,50,.14);
  --pill-l:26%;--pill-ring:40%;
}}
*{box-sizing:border-box}
html,body{margin:0;height:100%;overflow:hidden;background:var(--bg);color:var(--text);font:13px/1.45 var(--font);-webkit-font-smoothing:antialiased;-moz-osx-font-smoothing:grayscale}
/* minmax(0,1fr): a long row of chips scrolls instead of widening the page. */
body{display:grid;grid-template-rows:auto 1fr;grid-template-columns:minmax(0,1fr)}
body.boot *{transition:none!important}
button{font:inherit;color:inherit;background:none;border:0;padding:0;margin:0;cursor:pointer}
:focus{outline:none}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
::selection{background:var(--accent-soft)}
[hidden]{display:none!important}
kbd{display:inline-block;min-width:19px;text-align:center;font:500 11px/1 var(--font);color:var(--faint);border:1px solid var(--line2);border-bottom-width:2px;border-radius:5px;padding:3px 5px 2px;background:var(--bg2)}
img{-webkit-user-drag:none;user-select:none}

/* toolbar */
.top{user-select:none;border-bottom:1px solid var(--line)}
.bar{display:flex;align-items:center;gap:10px;height:50px;padding:0 14px 0 12px;background:var(--raise);min-width:0}
.bar .seg{background:transparent}
.bar .seg button[aria-selected=true]{background:var(--bg2)}
.bar2{display:flex;align-items:center;gap:12px;height:56px;padding:10px 24px 0;min-width:0}
.bar2 .search{width:440px;flex:0 1 440px;height:36px}
.bar2 .seg button{height:28px}
/* A status segment as well: it wraps under the search before the search gets cramped. */
.bar2.wrap{flex-wrap:wrap;height:auto;min-height:56px;row-gap:8px}
.bar3{display:flex;align-items:center;gap:16px;height:64px;padding:0 24px;min-width:0}
select.ptitle{flex:none;height:42px;max-width:340px;margin-left:-10px;padding:0 32px 0 10px;border-radius:10px;font-size:21px;font-weight:700;letter-spacing:-.01em;color:var(--text);background-color:transparent;background-position:right 11px center}
select.ptitle:hover,select.ptitle.on{color:var(--text)}
select.ptitle:hover{background-color:var(--bg2)}
.vsep{flex:none;width:1px;height:26px;background:var(--line2)}
.chips{display:flex;align-items:center;gap:8px;min-width:0;overflow-x:auto;padding:3px 2px;scrollbar-width:none}
.chips.over{mask-image:linear-gradient(90deg,#000 calc(100% - 28px),transparent)}
.chips::-webkit-scrollbar{display:none}
.chip{--h:220;flex:none;display:inline-flex;align-items:center;gap:7px;height:32px;padding:0 14px;border-radius:16px;font-size:14px;font-weight:600;white-space:nowrap;background:hsl(var(--h) 38% 52% / .17);color:hsl(var(--h) 62% var(--pill-l));transition:background-color .12s,box-shadow .12s,color .12s}
.chip:hover{background:hsl(var(--h) 42% 56% / .3)}
.chip.on{box-shadow:inset 0 0 0 1.5px hsl(var(--h) 62% var(--pill-ring) / .85)}
.chip.neutral{background:var(--bg2);color:var(--dim)}
.chip.neutral:hover{background:var(--hi);color:var(--text)}
.chip.neutral.on{background:var(--hi);color:var(--text);box-shadow:inset 0 0 0 1px var(--line2)}
.chip b{font-weight:500;opacity:.8;font-variant-numeric:tabular-nums}
.chips-none{color:var(--faint);white-space:nowrap}
.summary{flex:none;margin-left:auto;padding-left:12px;color:var(--faint);white-space:nowrap;font-variant-numeric:tabular-nums}
/* One worktree picked: its chip says it all. */
.one-wt .whead{display:none}
.seg{display:inline-flex;flex:none;gap:2px;padding:3px;border-radius:10px;background:var(--raise)}
.seg button{height:26px;padding:0 10px;border-radius:7px;color:var(--faint);font-weight:500;white-space:nowrap;transition:color .12s,background-color .12s,box-shadow .12s}
.seg button:hover{color:var(--text)}
.seg button[aria-selected=true]{background:var(--hi);color:var(--text);box-shadow:inset 0 1px 0 rgba(255,255,255,.05),0 1px 2px rgba(0,0,0,.35)}
.tabs button{height:28px;padding:0 12px;color:var(--dim)}
.tools{display:flex;align-items:center;gap:8px;min-width:0}
.search{display:flex;align-items:center;gap:7px;height:32px;width:250px;min-width:120px;flex:0 1 250px;padding:0 6px 0 10px;border-radius:9px;background:var(--raise);border:1px solid transparent;transition:border-color .12s,background-color .12s;cursor:text}
.search:hover{background:var(--raise2)}
.search:focus-within{border-color:var(--line2);background:var(--raise2)}
.search svg{flex:none;color:var(--faint)}
.search input{flex:1;min-width:0;height:100%;padding:0;background:none;border:0;color:var(--text);font:inherit;outline:none}
.search input::placeholder{color:var(--faint)}
.search input::-webkit-search-cancel-button{display:none}
.search kbd{transition:opacity .12s}
.search:focus-within kbd,.search.has kbd{opacity:0}
.times button,.status button{padding:0 9px;font-variant-numeric:tabular-nums}
select{appearance:none;-webkit-appearance:none;height:32px;max-width:190px;min-width:0;padding:0 28px 0 11px;border-radius:9px;border:1px solid transparent;color:var(--dim);font:inherit;cursor:pointer;text-overflow:ellipsis;transition:background-color .12s,color .12s;
  background:var(--raise) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='6' viewBox='0 0 10 6'%3E%3Cpath d='M1 1l4 4 4-4' fill='none' stroke='%237f848e' stroke-width='1.5' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E") no-repeat right 11px center}
select:hover{background-color:var(--raise2);color:var(--text)}
select.on{color:var(--accent)}
select option{background:var(--raise);color:var(--text)}
.btn{height:30px;padding:0 11px;border-radius:8px;color:var(--dim);white-space:nowrap;transition:background-color .12s,color .12s}
.btn:hover{background:var(--raise);color:var(--text)}
.btn.danger{color:var(--danger)}
.btn.danger:hover{background:rgba(224,108,117,.1)}
.q{color:var(--dim);margin-right:2px;white-space:nowrap}
.icon{width:30px;height:30px;flex:none;border-radius:8px;color:var(--faint);display:grid;place-items:center;font-weight:600;transition:background-color .12s,color .12s}
.icon:hover{background:var(--raise);color:var(--text)}

/* views */
main{position:relative;min-height:0}
.view{position:absolute;inset:0;overflow-y:auto;padding:22px 24px 48px;scrollbar-width:thin;scrollbar-color:var(--line2) transparent;transition:opacity .14s var(--ease),visibility 0s}
.view.off{opacity:0;visibility:hidden;pointer-events:none;transition:opacity .14s var(--ease),visibility 0s .14s}
.empty{display:none;place-items:center;text-align:center;color:var(--faint);min-height:60vh;padding:24px}
.is-empty .empty{display:grid}
.empty h2{margin:0 0 8px;font-size:15px;font-weight:600;color:var(--dim)}
.empty p{margin:0;line-height:1.9}
.empty .link{display:inline-flex;align-items:center;gap:6px;padding:2px 6px;border-radius:6px;color:var(--dim)}
.empty .link:hover{background:var(--raise);color:var(--text)}
.empty code{font:12px var(--mono);color:var(--dim);background:var(--raise);padding:3px 7px;border-radius:6px}
@keyframes enter{from{opacity:0;transform:scale(.96)}}
@keyframes copied{30%{transform:scale(.985)}}
@keyframes shimmer{to{background-position:-200% 0}}

/* agent screenshots: one section per worktree */
.wsec{margin-bottom:30px}
.whead{display:flex;align-items:center;gap:10px;height:28px;margin-bottom:10px}
.whead .wpill{padding:0 11px;font-size:13px}
.wcount{color:var(--dim);font-variant-numeric:tabular-nums}
.wwhen{color:var(--faint)}
.wmore{display:block;margin:12px auto 0;height:28px;padding:0 12px;border-radius:8px;color:var(--dim);font-size:13px;transition:background-color .12s,color .12s}
.wmore:hover{background:var(--raise);color:var(--text)}
.wpill{--h:220;flex:none;display:inline-block;max-width:100%;height:24px;line-height:24px;padding:0 10px;border-radius:12px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;background:hsl(var(--h) 38% 52% / .17);color:hsl(var(--h) 62% var(--pill-l));font-size:12px;font-weight:600;transition:background-color .12s,box-shadow .3s}
.wpill:hover{background:hsl(var(--h) 42% 56% / .3)}
.wpill.flash{box-shadow:0 0 0 2px hsl(var(--h) 60% var(--pill-ring) / .7)}
.agrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(214px,1fr));gap:14px}
.acard{position:relative;border-radius:12px;background:var(--card);cursor:pointer;user-select:none;box-shadow:0 0 0 2px transparent,inset 0 0 0 1px var(--line2);transition:background-color .12s,box-shadow .12s}
.acard:hover{background:var(--card-hi);box-shadow:0 0 0 2px transparent,inset 0 0 0 1px var(--line3)}
/* The selection only shows while the keyboard is in use. */
body.keys .acard.sel{box-shadow:0 0 0 2px var(--accent),inset 0 0 0 1px var(--line2)}
.acard.enter{animation:enter .22s var(--ease)}
.aimg{position:relative;aspect-ratio:16/10;background:var(--raise);overflow:hidden;border-radius:12px 12px 0 0}
.aimg.wait{background:linear-gradient(90deg,var(--raise) 0%,var(--raise2) 50%,var(--raise) 100%);background-size:200% 100%;animation:shimmer 1.4s linear infinite}
.aimg img{width:100%;height:100%;object-fit:cover;object-position:top center;display:block}
.aimg img.wide{object-fit:contain;object-position:center}
.agrp{position:absolute;top:8px;right:8px;height:18px;padding:0 6px;border-radius:5px;display:flex;align-items:center;background:var(--glass);color:var(--dim);font:600 11px/1 var(--font);font-variant-numeric:tabular-nums}
.afoot{display:grid;gap:5px;padding:9px 12px 11px}
.arow{display:flex;align-items:baseline;gap:10px;min-width:0}
.atitle{flex:1;min-width:0;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.acard.fresh .atitle::before{content:"";display:inline-block;width:6px;height:6px;margin:0 7px 1px 0;border-radius:50%;background:var(--accent);vertical-align:middle}
.atime{flex:none;color:var(--dim);font-size:12px;font-variant-numeric:tabular-nums}
.arow2{display:flex;align-items:center;gap:8px;min-width:0;height:20px}
.kind{flex:none;font:700 11px/1 var(--font);letter-spacing:.06em}
.kind.mock{color:var(--mock)}
.kind.live{color:var(--live)}
.adesc{flex:1;min-width:0;color:var(--dim);font-size:12px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.live{display:flex;align-items:center;gap:7px;margin-left:4px;color:var(--faint);font-size:12px;white-space:nowrap;font-variant-numeric:tabular-nums}
.live i{width:7px;height:7px;border-radius:50%;background:var(--live);box-shadow:0 0 0 3px rgba(152,195,121,.18)}
.live.off{color:var(--danger)}
.live.off i{background:var(--danger);box-shadow:0 0 0 3px rgba(224,108,117,.15)}

/* inbox */
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(236px,1fr));gap:16px;align-content:start}
.card{position:relative;border-radius:12px;background:var(--bg2);border:1px solid var(--line);overflow:hidden;cursor:pointer;user-select:none;transition:border-color .12s,box-shadow .16s,transform .16s var(--ease)}
.card:hover{border-color:var(--line2)}
body.keys .card.sel{border-color:rgba(97,175,239,.8);box-shadow:0 0 0 3px var(--accent-soft)}
.card.enter{animation:enter .22s var(--ease)}
.card.copied{animation:copied .5s var(--ease)}
.cimg{aspect-ratio:16/10;background:var(--raise);overflow:hidden}
.cimg img{width:100%;height:100%;object-fit:contain;display:block}
.cfoot{display:flex;align-items:center;gap:10px;height:50px;padding:0 12px 0 14px;border-top:1px solid var(--line)}
.lbl{flex:none;min-width:22px;font:700 22px/1 var(--font);letter-spacing:-.01em}
.pending .lbl{color:var(--ghost)}
.cnote{flex:1;min-width:0;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;cursor:text;border-radius:5px;padding:3px 5px;margin:0 -5px;transition:background-color .12s,color .12s}
.cnote:hover{background:var(--raise)}
/* Not .empty: that is the empty-state panel, which is display:none. */
.cnote.unset{color:transparent}
.card:hover .cnote.unset,body.keys .card.sel .cnote.unset{color:var(--ghost)}
.note-in{flex:1;min-width:0;height:28px;padding:0 8px;margin:0 -3px;border-radius:7px;border:1px solid var(--line2);background:var(--raise2);color:var(--text);font:inherit;outline:none}
.note-in:focus{border-color:rgba(97,175,239,.6)}
.ctime{flex:none;color:var(--faint);font-variant-numeric:tabular-nums}
.chint{position:absolute;top:9px;right:9px;height:22px;padding:0 8px;border-radius:7px;display:flex;align-items:center;background:var(--glass);backdrop-filter:blur(6px);color:var(--dim);font-size:12px;opacity:0;transform:translateY(-2px);transition:opacity .12s,transform .12s,color .12s;pointer-events:none}
.card:hover .chint{opacity:1;transform:none;pointer-events:auto}
.chint:hover{color:var(--text)}
.paste{display:flex;align-items:center;justify-content:center;gap:18px;height:132px;margin-bottom:22px;border:1.5px dashed var(--line2);border-radius:16px;background:var(--bg2);cursor:pointer;user-select:none;transition:border-color .15s,background-color .15s,height .2s var(--ease)}
.is-empty .paste{height:min(320px,48vh)}
.paste:hover{border-color:var(--line3);background:var(--paste-hi)}
.paste.ready{border-color:rgba(97,175,239,.42)}
.paste.over,.paste.got{border-color:var(--accent);border-style:solid;background:rgba(97,175,239,.07)}
.paste-icon{width:48px;height:48px;flex:none;border-radius:13px;display:grid;place-items:center;background:var(--raise);color:var(--dim);transition:background-color .15s,color .15s}
.paste.ready .paste-icon,.paste.over .paste-icon,.paste.got .paste-icon{background:var(--accent-soft);color:var(--accent)}
.paste-title{font-size:16px;font-weight:600;letter-spacing:-.005em}
.paste-title b{color:var(--accent);font-weight:700}
.pasted-note{color:var(--dim);font-weight:500}
.paste-sub{display:flex;align-items:center;gap:6px;margin-top:5px;color:var(--faint);white-space:nowrap}
.paste-sub .sep{color:var(--ghost);margin:0 3px}
.paste-sub button{color:var(--dim);text-decoration:underline;text-decoration-color:var(--line2);text-underline-offset:3px}
.paste-sub button:hover{color:var(--text);text-decoration-color:var(--dim)}
.inbox-tip{display:none;margin:4px 0 0;text-align:center;color:var(--faint)}
.is-empty .inbox-tip{display:block}

/* whiteboard reports */
a.wbcard{display:block;color:inherit;text-decoration:none}
.wbcard .cimg img{object-fit:cover;object-position:top}
.wbcard .cfoot{height:auto;min-height:50px;padding:9px 12px 9px 14px;align-items:flex-start;flex-direction:column;gap:3px}
.wbtitle{font-weight:600;color:var(--text);display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.wbcall{flex:none;font-size:11px;font-weight:700;letter-spacing:.05em;text-transform:uppercase;color:var(--faint)}
.wbcall.ready{color:var(--live)}.wbcall.changes{color:var(--danger)}.wbcall.insufficient{color:var(--mock)}
.wbcard .fpage{margin-top:0}
.fst .waiting,.wbwait b{color:var(--accent)}
.wbwait{color:var(--faint);font-size:12px}

/* plans under review */
.plgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:14px}
a.plcard{display:grid;gap:8px;padding:13px 15px 12px;border-radius:12px;background:var(--card);box-shadow:inset 0 0 0 1px var(--line2);color:inherit;text-decoration:none;transition:background-color .12s,box-shadow .12s}
a.plcard:hover{background:var(--card-hi);box-shadow:inset 0 0 0 1px var(--line3)}
a.plcard.waiting{box-shadow:0 0 0 2px var(--accent),inset 0 0 0 1px var(--line2)}
body.keys a.plcard.sel{box-shadow:0 0 0 2px var(--accent),0 0 0 5px var(--accent-soft)}
.plrow{display:flex;align-items:center;gap:9px;min-width:0}
.pllabel{font:700 12px/1 var(--mono);color:var(--dim)}
.plst{flex:none;display:inline-flex;align-items:center;gap:6px;height:20px;padding:0 8px;border-radius:10px;font:700 10.5px/1 var(--font);letter-spacing:.06em;text-transform:uppercase}
.plst.waiting{background:var(--accent-soft);color:var(--accent)}
.plst.waiting::before{content:"";width:6px;height:6px;border-radius:50%;background:var(--accent)}
.plst.changes{background:var(--mock-soft);color:var(--mock)}
.plst.approved{background:var(--live-soft);color:var(--live)}
.plst.held{background:rgba(224,108,117,.14);color:var(--danger)}
.plver{color:var(--faint);font-size:12px;white-space:nowrap}
.pltime{margin-left:auto;color:var(--dim);font-size:12px;white-space:nowrap}
.pltitle{font-size:15px;font-weight:650;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.plsrc{display:flex;align-items:center;gap:7px;min-width:0;font-size:12px;color:var(--dim)}
.plsrc .s{flex:none;font:700 10.5px/1 var(--font);letter-spacing:.06em;text-transform:uppercase;padding:4px 6px;border-radius:5px;background:var(--raise);box-shadow:inset 0 0 0 1px var(--line2)}
.plsrc .s.pm{color:var(--mock)}
.plsrc code{font:12px var(--mono);color:var(--dim);background:var(--raise);padding:2px 6px;border-radius:5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.plex{color:var(--dim);font-size:12.5px;line-height:1.55;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;border-left:2px solid var(--line3);padding-left:10px;min-height:1.55em}
.plfoot{display:flex;gap:10px;color:var(--faint);font-size:12px;align-items:center;min-width:0}
.plfoot b{color:var(--dim);font-weight:600}
.plfoot .ret{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.plfoot .go{margin-left:auto;color:var(--accent);font-weight:600;white-space:nowrap}
.plvers{display:flex;gap:4px;flex:none}
.plex.plgoal{color:var(--text);border-left-color:var(--accent)}
.plthumb{height:150px;padding:8px;border-radius:9px;background:var(--bg);box-shadow:inset 0 0 0 1px var(--line2);display:flex;align-items:center;justify-content:center;overflow:hidden}
.plthumb img{max-width:100%;max-height:100%;object-fit:contain}
.plchips{display:flex;gap:6px;flex-wrap:wrap;font-size:11.5px;color:var(--dim)}
.plchips span{padding:1px 8px;border-radius:9px;background:var(--bg2);box-shadow:inset 0 0 0 1px var(--line2)}
.plchips .q{color:#b392f0;box-shadow:inset 0 0 0 1px #b392f0}.plchips .r.high{color:var(--danger)}.plchips .r.medium{color:var(--mock)}
.plchips .pic{color:var(--accent);margin-left:auto}
.plvers i{width:16px;height:5px;border-radius:3px;background:var(--accent)}
.plvers i.changes{background:var(--danger)}.plvers i.approved{background:var(--live)}
.tabs button.dot{position:relative}
.tabs button.dot::after{content:"";position:absolute;top:5px;right:4px;width:7px;height:7px;border-radius:50%;background:var(--accent)}

/* feedback from the annotate.js overlay */
.fcard .cimg{position:relative}
span.wpill{cursor:default}
span.wpill:hover{background:hsl(var(--h) 38% 52% / .17)}
.whead .wbranch{color:var(--faint);font:12px var(--mono);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.cimg .noshot{position:absolute;inset:0;display:grid;place-items:center;color:var(--faint);font-size:12px}
.fnote{flex:1;min-width:0;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fpage{display:flex;align-items:center;gap:8px;height:30px;margin-top:-10px;padding:0 14px;color:var(--faint);font-size:12px;min-width:0}
.furl{flex:1;min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fst{flex:none;font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap}
.fst .done{color:var(--live)}
.fst .question{color:var(--mock)}
.fpins{display:grid;gap:10px;margin:0;padding:0;list-style:none}
.fpins li{display:grid;grid-template-columns:26px 1fr;gap:2px 10px}
.fpins .n{grid-row:span 3;width:22px;height:22px;border-radius:50%;display:grid;place-items:center;background:var(--danger);color:#fff;font:700 11px/1 var(--font)}
.fpins .n.done{background:var(--live)}
.fpins .n.question{background:var(--mock)}
.fpins .pnote{color:var(--text);white-space:pre-wrap}
.fpins .psrc{font:12px var(--mono);color:var(--faint);overflow-wrap:anywhere}
.fpins .preply{color:var(--dim)}
.fpins .pthread{display:grid;gap:4px;margin-top:2px}
.fpins .pmsg{padding:5px 9px;border-radius:8px;background:var(--raise);color:var(--dim);white-space:pre-wrap;overflow-wrap:anywhere}
.fpins .pmsg.user{margin-left:28px;background:var(--accent-soft);color:var(--text)}
.fpins .pmsg b{display:block;font-size:11px;font-weight:600;color:var(--faint)}
.fpins .pwait{font-size:12px;color:var(--faint)}
.vnone{position:absolute;inset:0;display:grid;place-items:center;color:var(--faint)}

/* zoom view */
.viewer{position:fixed;inset:0;z-index:20;display:grid;grid-template-rows:minmax(0,1fr) auto;background:var(--scrim);backdrop-filter:blur(8px);transition:opacity .14s var(--ease),visibility 0s}
.viewer.off{opacity:0;visibility:hidden;pointer-events:none;transition:opacity .14s var(--ease),visibility 0s .14s}
.stage{position:relative;min-height:0;min-width:0;overflow:hidden;display:grid;place-items:center;padding:36px 84px 14px}
.stage.actual{overflow:auto;place-items:safe center}
.frame{position:relative;flex:none;border-radius:10px;background:var(--bg2);box-shadow:var(--shadow);cursor:zoom-in}
.stage.actual .frame{cursor:zoom-out}
.frame img{position:absolute;inset:0;width:100%;height:100%;display:block;border-radius:10px}
.frame .ph{object-fit:cover;object-position:top center}
.nav{position:fixed;z-index:4;top:calc(50% - 40px);width:46px;height:46px;border-radius:50%;display:grid;place-items:center;background:var(--glass2);border:1px solid var(--line2);color:var(--dim);box-shadow:var(--shadow);transition:background-color .12s,color .12s,opacity .12s,transform .12s var(--ease)}
.nav:hover{background:var(--card-hi);color:var(--text)}
.nav:active{transform:scale(.94)}
.nav.prev{left:20px}.nav.next{right:20px}
.nav:disabled{opacity:.22;cursor:default;pointer-events:none}
.vtop{position:fixed;z-index:5;top:12px;right:16px;display:flex;align-items:center;gap:6px}
.vtop .btn{display:flex;align-items:center;gap:7px;background:var(--glass2)}
.vcap{display:grid;align-content:start;gap:3px;height:64px;padding:6px 28px 12px;min-width:0}
.viewer.agent .vcap{height:108px}
.cap-row{display:flex;align-items:center;gap:10px;height:28px;min-width:0}
.cap-row .kind{min-width:36px}
.title{font-size:14px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0;letter-spacing:-.005em}
.cap-row .wpill{max-width:40%}
.grp{flex:none;color:var(--faint);font:12px var(--mono);white-space:nowrap}
.spacer{flex:1;min-width:8px}
.when,.pos{flex:none;color:var(--faint);white-space:nowrap;font-variant-numeric:tabular-nums}
.newpill{flex:none;height:22px;padding:0 9px;border-radius:11px;background:var(--accent-soft);color:var(--accent);font-weight:600;font-size:12px;display:flex;align-items:center;gap:6px}
.newpill:hover{background:rgba(97,175,239,.26)}
.desc{color:var(--dim);max-width:120ch;height:3em;line-height:1.5;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.desc.more{cursor:pointer}
.viewer.expanded .vcap .desc{visibility:hidden}
.meta{display:flex;align-items:center;gap:14px;height:18px;color:var(--faint);font-size:12px;white-space:nowrap;overflow:hidden}
.meta a{color:var(--faint);text-decoration:none;overflow:hidden;text-overflow:ellipsis}
.meta a:hover{color:var(--dim);text-decoration:underline}
.meta .mono{font-family:var(--mono);font-size:12px}
.meta .tag{color:var(--dim)}
.vcap .lbl{font-size:24px}
.vnote{color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.vpath{font:12px var(--mono);color:var(--faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.descx{position:absolute;left:84px;right:84px;bottom:14px;z-index:3;max-height:55%;overflow:auto;padding:16px 18px;border-radius:12px;background:var(--panel);border:1px solid var(--line2);box-shadow:var(--shadow);opacity:0;transform:translateY(6px);visibility:hidden;transition:opacity .14s var(--ease),transform .14s var(--ease),visibility 0s .14s}
.descx.show{opacity:1;transform:none;visibility:visible;transition:opacity .14s var(--ease),transform .14s var(--ease),visibility 0s}
.descx h3{margin:0 0 8px;font-size:14px;font-weight:600}
.descx p{margin:0 0 12px;color:var(--dim);white-space:pre-wrap;line-height:1.55}
.descx dl{display:grid;grid-template-columns:auto 1fr;gap:4px 16px;margin:0;font-size:12px}
.descx dt{color:var(--faint)}
.descx dd{margin:0;color:var(--dim);overflow-wrap:anywhere}
.descx dd.mono{font:12px var(--mono)}

/* overlays */
.toast{position:fixed;z-index:40;left:50%;bottom:26px;display:flex;align-items:center;gap:12px;max-width:min(680px,calc(100vw - 32px));padding:9px 10px 9px 15px;border-radius:11px;background:var(--panel);border:1px solid var(--line2);box-shadow:var(--shadow);color:var(--text);font-size:13px;opacity:0;transform:translate(-50%,8px);visibility:hidden;transition:opacity .14s var(--ease),transform .14s var(--ease),visibility 0s .14s}
/* Over the zoom view the caption is at the bottom: show toasts at the top. */
body:has(.viewer:not(.off)) .toast{top:18px;bottom:auto}
.toast.show{opacity:1;transform:translate(-50%,0);visibility:visible;transition:opacity .14s var(--ease),transform .14s var(--ease),visibility 0s}
.toast .msg{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;padding-right:5px}
.toast .btn{height:26px;display:flex;align-items:center;gap:7px;padding:0 9px}
.toast .btn kbd{padding:2px 4px 1px;min-width:0}
.drop{position:fixed;inset:10px;z-index:30;display:grid;place-items:center;border:2px dashed var(--accent);border-radius:18px;background:var(--scrim);color:var(--text);font-size:15px;font-weight:600;opacity:0;visibility:hidden;transition:opacity .12s,visibility 0s .12s;pointer-events:none}
.drop.show{opacity:1;visibility:visible;transition:opacity .12s,visibility 0s}
.help{position:fixed;inset:0;z-index:35;display:grid;place-items:center;background:var(--scrim2);backdrop-filter:blur(4px)}
.help-card{width:min(1180px,calc(100vw - 32px));padding:22px 24px 18px;border-radius:14px;background:var(--bg2);border:1px solid var(--line2);box-shadow:var(--shadow);display:grid;grid-template-columns:repeat(4,1fr);gap:4px 32px}
.help-card h3{margin:0 0 8px;font-size:11px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--faint)}
.help-col{display:grid;align-content:start;gap:7px}
.help-row{display:flex;align-items:center;gap:10px;color:var(--dim)}
.help-row span:first-child{flex:none;width:86px;display:flex;gap:4px}
.help-foot{grid-column:1/-1;margin-top:12px;padding-top:12px;border-top:1px solid var(--line);color:var(--faint);font-size:12px;display:flex;gap:18px}

@media (prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
@media (max-width:1100px){.times button,.status button{padding:0 7px}.search{flex-basis:180px}}
@media (max-width:1100px){.summary{display:none}.help-card{grid-template-columns:repeat(2,1fr)}}
@media (max-width:640px){
  .bar{gap:6px;padding:0 8px}
  .tabs .lg,.tools .lg,#live-t{display:none}
  .bar2{flex-wrap:wrap;height:auto;gap:8px;padding:10px 16px 0}
  .bar2 .search{flex:1 1 100%;width:auto}
  .bar3{gap:10px;height:56px;padding:0 16px}
  select.ptitle{font-size:18px}
  .vsep{display:none}
  .view{padding:16px 16px 40px}
  .paste{height:auto;min-height:112px;padding:16px;gap:14px}
  .paste-sub{flex-wrap:wrap;white-space:normal}
  .stage{padding:16px 16px 8px}
  .nav{width:36px;height:36px;top:calc(50% - 60px)}
  .nav.prev{left:6px}.nav.next{right:6px}
  .vcap{padding:6px 16px 12px}
  .descx{left:16px;right:16px}
  .help-card{grid-template-columns:1fr;max-height:calc(100vh - 32px);overflow:auto}
}
</style>
</head>
<body class="boot">
<header class="top">
  <div class="bar">
    <nav class="seg tabs" role="tablist">
      <button role="tab" data-tab="inbox" aria-selected="false"><span class="lg">Screenshot </span>Inbox</button>
      <button role="tab" data-tab="agent" aria-selected="false">Agent<span class="lg"> Screenshots</span></button>
      <button role="tab" data-tab="plans" aria-selected="false">Plans</button>
      <button role="tab" data-tab="feedback" aria-selected="false">Feedback</button>
      <button role="tab" data-tab="whiteboard" aria-selected="false">Whiteboard</button>
    </nav>
    <span class="spacer"></span>
    <div class="tools" id="t-inbox" hidden>
      <input type="file" id="file" accept="image/png,image/jpeg,image/gif,image/webp" multiple hidden>
      <span id="clear-wrap" style="display:flex;align-items:center;gap:2px"><button class="btn" id="clear">Clear<span class="lg"> inbox</span></button></span>
    </div>
    <div class="tools" id="t-feedback" hidden>
      <span id="fclear-wrap" style="display:flex;align-items:center;gap:2px"><button class="btn" id="fclear">Clear<span class="lg"> feedback</span></button></span>
    </div>
    <div class="tools" id="t-whiteboard" hidden><span class="wbwait" id="wbwait"></span></div>
    <div class="tools" id="t-plans" hidden><span class="wbwait" id="plwait"></span>
      <span id="plclear-wrap" style="display:flex;align-items:center;gap:2px"><button class="btn" id="plclear">Clear<span class="lg"> plans</span></button></span>
    </div>
    <span class="live" id="live"><i></i><span id="live-t">live</span></span>
    <button class="icon" id="help-btn" title="Keyboard shortcuts" aria-label="Keyboard shortcuts">?</button>
  </div>
  <!-- The filter rows of each tab that has them, made by filterBar(). -->
</header>
<main>
  <section class="view off" id="v-agent">
    <div id="sections"></div>
    <div class="empty" id="a-none"><div><h2>No agent screenshots yet</h2><p>Agents publish them with <code>screenshot-inbox push shot.png --kind live --title "…"</code></p></div></div>
    <div class="empty" id="a-empty" hidden></div>
  </section>
  <section class="view off" id="v-inbox">
    <div class="paste" id="paste" role="button" tabindex="0" aria-label="Paste a screenshot from the clipboard">
      <div class="paste-icon"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="4" width="14" height="17" rx="2.5"/><path d="M9 4.5V3.8c0-.7.6-1.3 1.3-1.3h3.4c.7 0 1.3.6 1.3 1.3v.7"/><path d="M9 11h6M9 15h4"/></svg></div>
      <div><div class="paste-title" id="paste-title"></div><div class="paste-sub" id="paste-sub"></div></div>
    </div>
    <div class="grid" id="grid"></div>
    <p class="inbox-tip">Screenshots are named A, B, C… so you can tell an agent “see screenshot B”.</p>
  </section>
  <section class="view off" id="v-whiteboard">
    <div id="wbgrid"></div>
    <div class="empty" id="wb-empty"><div><h2>No whiteboard reports yet</h2><p>Ask an agent to <b>whiteboard</b> a branch or PR. Its reports in <code id="wb-dir">~/.cache/whiteboard</code> show up here;<br>open one to ask the agent about a pin, the verdict or a chapter, and read its answers on the page.</p></div></div>
    <div class="empty" id="wb-nomatch" hidden></div>
  </section>
  <section class="view off" id="v-plans">
    <div id="plgrid"></div>
    <div class="empty" id="pl-empty"><div><h2>No plans yet</h2><p>Ask an agent to write its plan to a file and put it up for review: <code>screenshot-inbox plan plans/x.md</code>.<br>Comment on or remove what you select, answer its questions, then request changes or approve. Your decision reaches the agent as a new turn.</p></div></div>
    <div class="empty" id="pl-nomatch" hidden></div>
  </section>
  <section class="view off" id="v-feedback">
    <div id="fgrid"></div>
    <div class="empty" id="f-empty"><div><h2>No feedback yet</h2><p>In an app served with the <code>inbox-annotate</code> Vite plugin (or <code>vite-annotate</code>), press <kbd>Alt</kbd> <kbd>A</kbd>,<br>pin what should change, add a note to each pin and press Send. Batches land here as F1, F2…</p></div></div>
    <div class="empty" id="f-nomatch" hidden></div>
  </section>
</main>
<div class="viewer off" id="viewer">
  <div class="stage" id="vstage">
    <div class="frame" id="vframe"><img class="ph" id="vph" alt=""><img id="vimg" alt=""><span class="vnone" id="vnone" hidden>No screenshot</span></div>
    <div class="descx" id="descx"></div>
  </div>
  <div class="vcap" id="vcap"></div>
  <button class="nav prev" id="vprev" aria-label="Previous"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 5l-7 7 7 7"/></svg></button>
  <button class="nav next" id="vnext" aria-label="Next"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5l7 7-7 7"/></svg></button>
  <div class="vtop"><button class="btn" id="vclose">Close <kbd>esc</kbd></button></div>
</div>
<div class="toast" id="toast" role="status"></div>
<div class="drop" id="drop">Drop to add to the inbox</div>
<div class="help" id="help" hidden><div class="help-card" id="help-card"></div></div>
<script>window.__SI__ = null/*__BOOT__*/;</script>
<script>
'use strict';
const BOOT = window.__SI__ || {items: {inbox: [], agent: [], feedback: [], whiteboard: []}, etag: null, root: ''};
const $ = id => document.getElementById(id);
const W = {'X-Screenshot-Inbox': '1'};
const MAC = /Mac|iPhone|iPad/.test(navigator.platform);
const MOD = MAC ? '⌘' : 'Ctrl';
const reduceMotion = matchMedia('(prefers-reduced-motion: reduce)');
const TIMES = [['5m', '5m', 3e5], ['15m', '15m', 9e5], ['1h', '1h', 36e5], ['4h', '4h', 144e5], ['today', 'Today', -1], ['any', 'Any', 0]];
const TABS = ['inbox', 'agent', 'plans', 'feedback', 'whiteboard'];
const TIME_WORDS = {'5m': 'in the last 5 minutes', '15m': 'in the last 15 minutes', '1h': 'in the last hour', '4h': 'in the last 4 hours', today: 'today', any: ''};

const saved = {
  get(k, d) { try { const v = localStorage.getItem('si.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem('si.' + k, JSON.stringify(v)); } catch {} },
};

const S = {
  tab: ['inbox', 'feedback', 'whiteboard', 'plans'].includes(saved.get('tab')) ? saved.get('tab') : 'agent',
  data: {inbox: [], agent: [], feedback: [], whiteboard: []},
  etag: BOOT.etag,
  list: [],        // agent screenshots after filters, newest first
  groups: [],      // the same, per worktree: [{key, items}], latest activity first
  groupOf: new Map(),
  open: new Set(), // worktree sections showing everything, not just two rows
  sel: null,       // selected agent screenshot in the grid
  inSel: null,     // selected inbox screenshot
  fSel: null,      // selected feedback batch
  fList: [],       // feedback in the order shown: grouped by worktree, newest first
  wbSel: null,     // selected whiteboard report
  plSel: null,     // selected plan
  plList: [],      // plans after filters
  viewer: null,    // the zoom view: {tab: 'agent' | 'inbox' | 'feedback', id}
  fit: true,
  expanded: false,
  fresh: new Set(),
  uploading: 0,
  clearing: false,
  fClearing: false,
  plClearing: false,
};

const E = {
  tabs: [...document.querySelectorAll('.tabs button')],
  live: $('live'), liveT: $('live-t'), tInbox: $('t-inbox'),
  tWhiteboard: $('t-whiteboard'), vWhiteboard: $('v-whiteboard'), wbgrid: $('wbgrid'), wbwait: $('wbwait'), wbEmpty: $('wb-empty'), wbNomatch: $('wb-nomatch'),
  tPlans: $('t-plans'), vPlans: $('v-plans'), plgrid: $('plgrid'), plwait: $('plwait'), plClearWrap: $('plclear-wrap'), plEmpty: $('pl-empty'), plNomatch: $('pl-nomatch'),
  tFeedback: $('t-feedback'), vFeedback: $('v-feedback'), fgrid: $('fgrid'), fClearWrap: $('fclear-wrap'), fEmpty: $('f-empty'), fNomatch: $('f-nomatch'), vnone: $('vnone'),
  vAgent: $('v-agent'), vInbox: $('v-inbox'), sections: $('sections'), aNone: $('a-none'), aEmpty: $('a-empty'),
  grid: $('grid'), paste: $('paste'), pasteTitle: $('paste-title'), pasteSub: $('paste-sub'),
  file: $('file'), clearWrap: $('clear-wrap'),
  viewer: $('viewer'), vstage: $('vstage'), vframe: $('vframe'), vimg: $('vimg'), vph: $('vph'), descx: $('descx'),
  vcap: $('vcap'), vprev: $('vprev'), vnext: $('vnext'), vclose: $('vclose'),
  toast: $('toast'), drop: $('drop'), help: $('help'), helpCard: $('help-card'), helpBtn: $('help-btn'),
};

/* ------------------------------------------------------------ helpers */

const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const hm = d => d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'});
function ago(t) {
  const s = (Date.now() - t) / 1000;
  if (s < 45) return 'just now';
  if (s < 3600) return Math.max(1, Math.floor(s / 60)) + 'm ago';
  const d = new Date(t), today = new Date(); today.setHours(0, 0, 0, 0);
  if (t >= +today) return Math.floor(s / 3600) + 'h ago';
  if (t >= +today - 864e5) return 'Yesterday ' + hm(d);
  return d.toLocaleDateString([], {month: 'short', day: 'numeric'}) + ' ' + hm(d);
}
const full = t => new Date(t).toLocaleString([], {weekday: 'short', year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit'});
const kbd = k => `<kbd>${esc(k)}</kbd>`;
const kindLabel = it => it.kind === 'live' ? 'LIVE' : 'MOCK';
// "repo / worktree", or just the worktree once a project is picked.
const pillText = it => FA.project ? (it.worktree || it.project) : it.project + (it.worktree ? ' / ' + it.worktree : '');
// A stable, muted colour per worktree, outside the greens and ambers of LIVE and MOCK.
function hue(key) {
  let h = 2166136261;
  for (let i = 0; i < key.length; i++) h = Math.imul(h ^ key.charCodeAt(i), 16777619);
  return (110 + (h >>> 0) % 280) % 360;
}
const pillHtml = (it, extra = '') => `<button class="wpill${extra}" data-key="${esc(it.key)}" style="--h:${hue(it.key)}">${esc(pillText(it))}</button>`;
function clock(t) {
  const d = new Date(t), today = new Date(); today.setHours(0, 0, 0, 0);
  if (t >= +today) return hm(d);
  return d.toLocaleDateString([], {month: 'short', day: 'numeric'}) + ' ' + hm(d);
}

let toastTimer = 0, asking = null;
function toast(msg) {
  if (asking) return;
  E.toast.innerHTML = `<span class="msg">${esc(msg)}</span>`;
  E.toast.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => E.toast.classList.remove('show'), 1500);
}
function ask(msg, action) {
  return new Promise(resolve => {
    clearTimeout(toastTimer);
    asking = resolve;
    E.toast.innerHTML = `<span class="msg">${esc(msg)}</span><button class="btn danger" data-v="1">${esc(action)} ${kbd('↵')}</button><button class="btn" data-v="0">Cancel ${kbd('esc')}</button>`;
    E.toast.classList.add('show');
  });
}
function answer(v) {
  const r = asking; if (!r) return;
  asking = null; E.toast.classList.remove('show'); r(v);
}
E.toast.addEventListener('click', e => { const b = e.target.closest('[data-v]'); if (b) answer(b.dataset.v === '1'); });

async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch {}
  const ta = document.createElement('textarea');
  ta.value = text; ta.style.cssText = 'position:fixed;opacity:0;top:0;left:0';
  document.body.append(ta); ta.select();
  let ok = false; try { ok = document.execCommand('copy'); } catch {}
  ta.remove(); return ok;
}

async function api(method, url, body, headers) {
  const r = await fetch(url, {method, body, headers: {...W, ...(headers || {})}});
  if (!r.ok) { let m = r.statusText; try { m = (await r.json()).error || m; } catch {} throw new Error(m); }
  return r.json();
}

/* ------------------------------------------------------------- images */

// Image URLs carry the item id and never change, so a src that decoded once
// can be shown again at once.
const loaded = new Set();
const localSrc = new Map();   // pasted images still in memory: id -> blob URL
const srcOf = it => it.src || localSrc.get(it.id) || '';
const thumbOf = it => localSrc.get(it.id) || it.thumb || '';

function showImage(img, ph, it, defer, onReady) {
  const src = srcOf(it), thumb = thumbOf(it);
  clearTimeout(img._t);
  img._want = src;
  if (loaded.has(src)) {
    if (img.getAttribute('src') !== src) img.src = src;
    img.style.visibility = ''; ph.hidden = true;
    return;
  }
  if (thumb) { if (ph.getAttribute('src') !== thumb) ph.src = thumb; ph.hidden = false; }
  else { ph.hidden = true; ph.removeAttribute('src'); }
  img.style.visibility = 'hidden';
  const load = () => {
    if (img._want !== src) return;
    img.src = src;
    img.decode().then(() => {
      loaded.add(src);
      if (img._want !== src) return;
      img.style.visibility = ''; ph.hidden = true;
      onReady && onReady(img);
    }, () => {});
  };
  // While a key is held, show thumbnails and fetch the full image only once
  // the user settles.
  if (defer) img._t = setTimeout(load, 90); else load();
}

function fitFrame(stage, frame, w, h, fit) {
  const cs = getComputedStyle(stage);
  const aw = Math.max(40, stage.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight));
  const ah = Math.max(40, stage.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom));
  if (!w || !h) { w = aw; h = ah; }
  // Actual size is one image pixel per screen pixel, so an @2x capture is not doubled on a Retina screen.
  const s = fit ? Math.min(aw / w, ah / h, 1) : 1 / (devicePixelRatio || 1);
  frame.style.width = Math.max(1, Math.round(w * s)) + 'px';
  frame.style.height = Math.max(1, Math.round(h * s)) + 'px';
  stage.classList.toggle('actual', !fit);
}

function natural(it, img) {
  if (img.naturalWidth && (img.naturalWidth !== it.w || img.naturalHeight !== it.h)) {
    it.w = img.naturalWidth; it.h = img.naturalHeight;
    relayout();
  }
  if (!it.thumb && !it.pending) wantThumb(it);
}

const pre = new Map();
let preTimer = 0;
function preloadAround(list, i) {
  clearTimeout(preTimer);
  preTimer = setTimeout(() => {
    const near = [i + 1, i - 1, i + 2, i - 2].map(k => list[k]).filter(Boolean);
    const keep = new Set(near.map(srcOf));
    for (const src of pre.keys()) if (!keep.has(src)) pre.delete(src);
    for (const it of near) {
      const src = srcOf(it);
      if (!src || loaded.has(src) || pre.has(src)) continue;
      const im = new Image();
      im.decoding = 'async'; im.src = src; pre.set(src, im);
      im.decode().then(() => { loaded.add(src); natural(it, im); }, () => {});
    }
  }, 120);
}

/* thumbnails: made here, from the full image, and kept by the server */
const thumbQ = [], thumbWanted = new Set();
let thumbBusy = 0;
function wantThumb(it) {
  if (!it || it.thumb || it.pending || !it.src || thumbWanted.has(it.id)) return;
  thumbWanted.add(it.id); thumbQ.push(it); pumpThumbs();
}
function pumpThumbs() {
  while (thumbBusy < 3 && thumbQ.length) {
    // Most recently wanted first, so what is on screen now wins.
    const it = thumbQ.pop(); thumbBusy++;
    makeThumb(it).catch(() => {}).finally(() => { thumbBusy--; pumpThumbs(); });
  }
}
async function makeThumb(it, blob) {
  blob = blob || await (await fetch(it.src)).blob();
  let w = it.w, h = it.h;
  if (!w || !h) { const b = await createImageBitmap(blob); w = b.width; h = b.height; b.close(); }
  const s = Math.min(1, 560 / w), rw = Math.max(1, Math.round(w * s)), rh = Math.max(1, Math.round(h * s));
  let bmp;
  try { bmp = await createImageBitmap(blob, {resizeWidth: rw, resizeHeight: rh, resizeQuality: 'high'}); }
  catch { bmp = await createImageBitmap(blob); }
  const c = document.createElement('canvas');
  c.width = rw; c.height = Math.min(rh, 1400);
  const ctx = c.getContext('2d');
  ctx.imageSmoothingQuality = 'high';
  ctx.drawImage(bmp, 0, 0, rw, rh);
  bmp.close && bmp.close();
  const out = await new Promise(r => c.toBlob(r, 'image/webp', 0.86));
  if (!out) return;
  await api('POST', '/api/thumb/' + it.id, out, {'Content-Type': out.type});
  it.thumb = '/t/' + it.id;
  const a = acards.get(it.id); if (a) setCardImage(a, it);
  const c2 = cardNodes.get(it.id); if (c2) fillCard(c2, it);
  const c3 = fNodes.get(it.id); if (c3) fillFCard(c3, it);
}
let warmTimer = 0;
function warmThumbs(list, i) {
  clearTimeout(warmTimer);
  warmTimer = setTimeout(() => {
    for (let d = 30; d >= 0; d--) { wantThumb(list[i + d]); if (d && d <= 15) wantThumb(list[i - d]); }
  }, 200);
}
const io = new IntersectionObserver(entries => {
  for (const e of entries) if (e.isIntersecting) wantThumb(byId.get(e.target.dataset.id));
}, {rootMargin: '700px 0px'});

/* --------------------------------------------------------------- data */

let byId = new Map();
function prep(data) {
  for (const it of data.agent) {
    it.w = it.width || 0; it.h = it.height || 0;
    // Repo and worktree names are directory names, so neither contains a slash.
    it.key = it.project + '/' + (it.worktree || '');
    it.hay = [it.title, it.description, it.file, it.source_name, it.project, it.worktree, it.branch, (it.tags || []).join(' '), it.kind, it.agent, it.url, it.ref].join(' ').toLowerCase();
  }
  for (const it of data.inbox) { it.w = it.width || 0; it.h = it.height || 0; }
  data.feedback = data.feedback || [];
  for (const it of data.feedback) {
    it.w = it.width || 0; it.h = it.height || 0; it.key = it.project + '/' + (it.worktree || '');
    it.hay = [it.label, it.title, it.url, it.note, ...it.pins.map(p => p.note + ' ' + p.source), it.project, it.worktree, it.branch].join(' ').toLowerCase();
  }
  data.whiteboard = data.whiteboard || [];
  // A report's branch is what a worktree is to the other tabs.
  for (const it of data.whiteboard) {
    it.key = it.project + '/' + it.head;
    it.hay = [it.title, it.tagline, it.project, it.head, it.head_sha, it.base, it.call, it.risk].join(' ').toLowerCase();
  }
  data.plans = data.plans || [];
  for (const it of data.plans) {
    it.key = it.project + '/' + (it.worktree || '');
    it.hay = [it.label, it.title, it.excerpt, it.source_name, it.project, it.worktree, it.branch, it.agent].join(' ').toLowerCase();
  }
  return data;
}

function apply(data, fromPoll) {
  prep(data);
  const known = new Set(S.data.agent.map(i => i.id));
  for (const it of [...data.agent, ...data.inbox, ...data.feedback]) {
    const old = byId.get(it.id);
    if (old && old.w && (!it.w || !it.h)) { it.w = old.w; it.h = old.h; }
  }
  data.inbox = [...S.data.inbox.filter(i => i.pending), ...data.inbox];
  // A zoom view showing a worktree's newest screenshot follows its new arrivals.
  const v = S.viewer;
  const follow = v && v.tab === 'agent' && viewList()[0] && viewList()[0].id === v.id;
  S.data = data;
  byId = new Map([...data.agent, ...data.inbox, ...data.feedback].map(i => [i.id, i]));
  if (fromPoll) for (const it of data.agent) if (!known.has(it.id)) S.fresh.add(it.id);
  for (const f of BARS) buildFilters(f);
  refreshAgent();
  renderInbox();
  renderFeedback();
  renderWhiteboard();
  renderPlans();
  if (v) {
    const list = viewList();
    if (follow && list[0]) v.id = list[0].id;
    if (list.some(i => i.id === v.id)) renderViewer(); else closeViewer();
  }
}

let polling = false, online = true, lastOk = Date.now();
async function poll() {
  if (polling || document.hidden || S.uploading) return;
  polling = true;
  try {
    const r = await fetch('/api/items', {cache: 'no-store', headers: S.etag ? {'If-None-Match': S.etag} : {}});
    online = r.ok || r.status === 304; if (online) lastOk = Date.now();
    if (r.status === 200) { S.etag = r.headers.get('ETag'); apply(await r.json(), true); }
  } catch { online = false; }
  finally { polling = false; renderLive(); }
}
function renderLive() {
  const s = Math.max(0, Math.round((Date.now() - lastOk) / 1000));
  E.live.classList.toggle('off', !online);
  E.liveT.innerHTML = online ? `live<span class="ago"> · updated ${s}s ago</span>` : `offline<span class="ago"> · last update ${ago(lastOk)}</span>`;
  E.live.title = online ? 'Checking for new screenshots every few seconds' : "Can't reach the server";
}

/* ------------------------------------------------------------ filters */

// The two filter rows under the tab bar, a pair per tab that has them: search,
// time and, outside Agent Screenshots, status; then the project as the title
// and its worktrees (a whiteboard report's branches) as chips. Each tab keeps
// its own choices, Agent Screenshots under the keys it always used.
const BARS = [];
const NO_GIT = 'No git checkout';
const projOf = it => it.project || NO_GIT;
const SINCE = {'5m': ' · last 5 min', '15m': ' · last 15 min', '1h': ' · last hour', '4h': ' · last 4 hours', today: ' · today', any: ''};
const SEARCH_SVG = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><circle cx="7" cy="7" r="4.75"/><path d="M10.5 10.5L14 14"/></svg>';

// o: items(), render({top}), view, none and nomatch (the empty panels), the
// default time, placeholder, noun, group (what a section is), sub (what the chips
// below a project are) and subOf(it), and statuses: [key, label, "no …" words, test].
function filterBar(tab, o) {
  const pre = tab === 'agent' ? '' : tab + '.', statuses = o.statuses || [];
  const time = saved.get(pre + 'time'), status = saved.get(pre + 'status');
  const row1 = document.createElement('div'), row2 = document.createElement('div');
  row1.className = 'bar2' + (statuses.length ? ' wrap' : ''); row2.className = 'bar3';
  row1.hidden = row2.hidden = true;
  row1.innerHTML = `<label class="search">${SEARCH_SVG}<input type="search" placeholder="${esc(o.placeholder)}" spellcheck="false" autocomplete="off"><kbd>/</kbd></label><div class="seg times"></div>`
    + (statuses.length ? '<div class="seg status" aria-label="Status"></div>' : '');
  row2.innerHTML = '<select class="ptitle" aria-label="Project"></select><span class="vsep"></span><div class="chips"></div><span class="summary"></span>';
  document.querySelector('.top').append(row1, row2);
  const f = {
    tab, o, row1, row2, statuses,
    search: row1.querySelector('.search'), input: row1.querySelector('input'), times: row1.querySelector('.times'), seg: row1.querySelector('.status'),
    proj: row2.querySelector('select'), chips: row2.querySelector('.chips'), summary: row2.querySelector('.summary'),
    time: TIMES.some(t => t[0] === time) ? time : o.time,
    status: statuses.some(st => st[0] === status) ? status : '',
    project: saved.get(pre + 'project', '') || '',
    worktree: saved.get(pre + 'worktree', '') || '',
    q: '', cutoff: 0, chipsHtml: '', sig: '',
    keep: (k, v) => saved.set(pre + k, v),
  };
  f.times.innerHTML = TIMES.map(([k, label]) => `<button data-time="${k}" aria-selected="${k === f.time}">${label}</button>`).join('');
  if (f.seg) f.seg.innerHTML = [['', 'All'], ...statuses].map(([k, label]) => `<button data-status="${k}" aria-selected="${k === f.status}">${label}</button>`).join('');
  f.cutoff = computeCutoff(f);

  f.input.addEventListener('input', () => onSearch(f));
  for (const n of [f.times, f.seg, f.chips, o.nomatch]) if (n) n.addEventListener('mousedown', e => e.preventDefault());
  f.times.addEventListener('click', e => { const b = e.target.closest('[data-time]'); if (b) setTime(f, b.dataset.time); });
  if (f.seg) f.seg.addEventListener('click', e => { const b = e.target.closest('[data-status]'); if (b) setStatus(f, b.dataset.status); });
  f.proj.addEventListener('change', () => { f.proj.blur(); setProject(f, f.proj.value); });
  f.chips.addEventListener('click', e => {
    const c = e.target.closest('.chip'); if (!c) return;
    if (c.dataset.project !== undefined) { setProject(f, c.dataset.project); return; }
    f.worktree = c.dataset.wt && c.dataset.wt !== f.worktree ? c.dataset.wt : '';
    f.keep('worktree', f.worktree);
    o.render({top: true});
  });
  f.chips.addEventListener('scroll', () => fadeChips(f), {passive: true});
  f.chips.addEventListener('wheel', e => {
    if (Math.abs(e.deltaY) > Math.abs(e.deltaX)) { f.chips.scrollLeft += e.deltaY; e.preventDefault(); }
  }, {passive: false});
  o.nomatch.addEventListener('click', e => {
    const a = e.target.closest('[data-act]'); if (!a) return;
    if (a.dataset.act === 'any') setTime(f, 'any');
    else if (a.dataset.act === 'search') { f.input.value = ''; onSearch(f); }
    else if (a.dataset.act === 'status') setStatus(f, '');
    else clearProject(f);
  });
  BARS.push(f);
  return f;
}
const barOf = tab => BARS.find(f => f.tab === tab);

function computeCutoff(f) {
  if (f.time === 'any') return 0;
  if (f.time === 'today') { const d = new Date(); d.setHours(0, 0, 0, 0); return +d; }
  return Date.now() - TIMES.find(t => t[0] === f.time)[2];
}

// Time, search and status: what the chips count.
function matchBase(f) {
  const terms = f.q.toLowerCase().split(/\s+/).filter(Boolean), st = f.statuses.find(x => x[0] === f.status);
  return it => it.t >= f.cutoff && terms.every(w => it.hay.includes(w)) && (!st || st[3](it));
}
function applyFilters(f) {
  const base = matchBase(f);
  return f.o.items().filter(it => base(it)
    && (!f.project || projOf(it) === f.project)
    && (!f.worktree || it.key === f.worktree));
}

// The third level: projects as chips, or a project's worktrees as chips. `n`
// items are shown, in `w` sections.
function renderChips(f, n, w) {
  const all = f.o.items(), base = all.filter(matchBase(f));
  let html;
  if (!f.project) {
    const counts = new Map();
    for (const it of base) counts.set(projOf(it), (counts.get(projOf(it)) || 0) + 1);
    html = [...counts].map(([p, n]) => `<button class="chip neutral" data-project="${esc(p)}">${esc(p)} <b>${n}</b></button>`).join('');
  } else {
    const inProject = base.filter(i => projOf(i) === f.project), counts = new Map();
    for (const it of inProject) { const c = counts.get(it.key); if (c) c.n++; else counts.set(it.key, {it, n: 1}); }
    if (f.worktree && !counts.has(f.worktree)) { const it = all.find(i => i.key === f.worktree); if (it) counts.set(f.worktree, {it, n: 0}); }
    html = `<button class="chip neutral${f.worktree ? '' : ' on'}" data-wt="">All ${f.o.sub} <b>${inProject.length}</b></button>`
      + [...counts].map(([k, {it, n}]) => `<button class="chip${k === f.worktree ? ' on' : ''}" data-wt="${esc(k)}" style="--h:${hue(k)}">${esc(f.o.subOf(it))} <b>${n}</b></button>`).join('');
  }
  if (!base.length) html = `<span class="chips-none">${all.length ? 'No matches' : 'Nothing yet'}</span>`;
  if (html !== f.chipsHtml) { f.chips.innerHTML = html; f.chipsHtml = html; }
  fadeChips(f);
  // One section already says how many it holds.
  f.summary.hidden = w < 2;
  f.summary.textContent = `${n} ${f.o.noun[n === 1 ? 0 : 1]} · ${w} ${f.o.group}${w === 1 ? '' : 's'}` + SINCE[f.time];
}

// Fade the chips' right edge only while more of them are scrolled out of sight.
function fadeChips(f) {
  const c = f.chips;
  c.classList.toggle('over', c.scrollLeft + c.clientWidth < c.scrollWidth - 1);
}

function buildFilters(f) {
  const projects = [], seenP = new Set(), seenW = new Set();
  for (const it of f.o.items()) {
    const p = projOf(it);
    if (!seenP.has(p)) { seenP.add(p); projects.push(p); }
    if (!f.project || p === f.project) seenW.add(it.key);
  }
  if (f.project && !seenP.has(f.project)) f.project = '';
  if (f.worktree && !seenW.has(f.worktree)) f.worktree = '';
  const sig = projects.join('\n') + '|' + f.project;
  if (sig === f.sig) return;
  f.sig = sig;
  f.proj.innerHTML = '<option value="">All projects</option>' + projects.map(p => `<option value="${esc(p)}">${esc(p)}</option>`).join('');
  f.proj.value = f.project;
  f.proj.classList.toggle('on', !!f.project);
  fitTitle(f);
}
// A <select> is as wide as its longest option; size the title to the one shown.
function fitTitle(f) {
  const m = document.createElement('span');
  m.style.cssText = 'position:absolute;visibility:hidden;white-space:pre;font:700 21px var(--font);letter-spacing:-.01em';
  m.textContent = f.proj.selectedOptions[0] ? f.proj.selectedOptions[0].textContent : '';
  document.body.append(m);
  f.proj.style.width = Math.ceil(m.getBoundingClientRect().width) + 46 + 'px';
  m.remove();
}

function setTime(f, k) {
  f.time = k; f.keep('time', k);
  f.cutoff = computeCutoff(f);
  for (const b of f.times.children) b.setAttribute('aria-selected', String(b.dataset.time === k));
  f.o.render({top: true});
}
function setStatus(f, k) {
  f.status = k; f.keep('status', k);
  for (const b of f.seg.children) b.setAttribute('aria-selected', String(b.dataset.status === k));
  f.o.render({top: true});
}
function onSearch(f) {
  f.q = f.input.value.trim();
  f.search.classList.toggle('has', !!f.input.value);
  f.o.render({top: true});
}
function setProject(f, p) {
  f.project = p; f.worktree = '';
  f.keep('project', p); f.keep('worktree', '');
  buildFilters(f); f.o.render({top: true});
}
function filterToWorktree(f, key) {
  const it = f.o.items().find(x => x.key === key); if (!it) return;
  f.project = projOf(it); f.worktree = key;
  f.keep('project', f.project); f.keep('worktree', key);
  buildFilters(f); f.o.render({top: true});
}
function clearWorktree(f) {
  f.worktree = ''; f.keep('worktree', '');
  buildFilters(f); f.o.render({top: true});
}
function clearProject(f) {
  f.project = f.worktree = ''; f.keep('project', ''); f.keep('worktree', '');
  buildFilters(f); f.o.render({top: true});
}

// Nothing to show: the tab's "none yet" panel, or what the filters hide and
// how to show it again.
function renderEmpty(f, shown) {
  const any = f.o.items().length > 0;
  f.o.view.classList.toggle('is-empty', !shown);
  f.o.none.hidden = any; f.o.nomatch.hidden = !any;
  if (!shown && any) f.o.nomatch.innerHTML = emptyHtml(f);
}
function emptyHtml(f) {
  const st = f.statuses.find(x => x[0] === f.status), bits = [];
  if (f.q) bits.push(`matching “${esc(f.q)}”`);
  if (f.project) bits.push('in ' + esc(f.project));
  if (TIME_WORDS[f.time]) bits.push(TIME_WORDS[f.time]);
  const hints = [];
  if (f.time !== 'any') hints.push(`<button class="link" data-act="any">${kbd('6')} any time</button>`);
  if (f.q) hints.push(`<button class="link" data-act="search">${kbd('esc')} clear search</button>`);
  if (f.project || f.worktree) hints.push('<button class="link" data-act="all">All projects</button>');
  if (st) hints.push('<button class="link" data-act="status">Any status</button>');
  return `<div><h2>${[st ? 'No ' + st[2] : 'Nothing', ...bits].join(' ')}</h2><p>${hints.join('&nbsp;&nbsp;·&nbsp;&nbsp;')}</p></div>`;
}

// The filter rows' keys, on every tab that has them.
function filterKeys(f, key) {
  if (key === '/') { f.input.focus(); f.input.select(); }
  else if (/^[1-6]$/.test(key)) setTime(f, TIMES[+key - 1][0]);
  else if (key === 'Escape') {
    if (f.q) { f.input.value = ''; onSearch(f); }
    else if (f.worktree) clearWorktree(f);
    else if (f.project) clearProject(f);
    else return false;
  } else return false;
  return true;
}

const FA = filterBar('agent', {
  items: () => S.data.agent, render: o => refreshAgent(o),
  view: E.vAgent, none: E.aNone, nomatch: E.aEmpty,
  time: 'today', placeholder: 'Search titles, descriptions, worktrees…',
  noun: ['screenshot', 'screenshots'], group: 'worktree', sub: 'worktrees', subOf: it => it.worktree || '(no worktree)',
});

/* ---------------------------------------------------------- agent grid */

const acards = new Map(), secNodes = new Map();
const CARD_MIN = 214, GAP = 14;
let cols = 0;
const computeCols = () => Math.max(1, Math.floor((E.sections.clientWidth + GAP) / (CARD_MIN + GAP)));

function setCardImage(n, it) {
  const img = n._img, s = thumbOf(it);
  img.classList.toggle('wide', it.w / it.h > 2.2);
  if (s) { if (img.getAttribute('src') !== s) img.src = s; img.hidden = false; n._box.classList.remove('wait'); }
  else { img.hidden = true; n._box.classList.add('wait'); }
}
function acardNode(it) {
  let n = acards.get(it.id);
  if (!n) {
    n = document.createElement('div');
    n.className = 'acard' + (S.fresh.has(it.id) ? ' enter' : '');
    n.dataset.id = it.id;
    n.innerHTML = `<div class="aimg"><img alt="" decoding="async" draggable="false">`
      + (it.group_size > 1 ? `<span class="agrp">${it.group_index + 1}/${it.group_size}</span>` : '')
      + `</div><div class="afoot"><div class="arow"><span class="atitle">${esc(it.title)}</span><span class="atime"></span></div>`
      + `<div class="arow2"><span class="kind ${it.kind}">${kindLabel(it)}</span><span class="adesc">${esc(it.description || '')}</span></div></div>`;
    n._box = n.firstChild; n._img = n._box.firstChild;
    n._time = n.querySelector('.atime');
    acards.set(it.id, n);
    io.observe(n);
  }
  setCardImage(n, it);
  n._time.textContent = clock(it.t); n._time.title = ago(it.t) + ' · ' + full(it.t);
  n.classList.toggle('fresh', S.fresh.has(it.id));
  return n;
}

function secNode(g) {
  let n = secNodes.get(g.key);
  if (!n) {
    n = document.createElement('section');
    n.className = 'wsec'; n.dataset.key = g.key;
    n.innerHTML = `<header class="whead"><button class="wpill" data-key="${esc(g.key)}" style="--h:${hue(g.key)}"></button><span class="wcount"></span><span class="wwhen">latest <span></span></span></header><div class="agrid"></div><button class="wmore"></button>`;
    n._pill = n.querySelector('.wpill'); n._count = n.querySelector('.wcount');
    n._when = n.querySelector('.wwhen span'); n._grid = n.querySelector('.agrid'); n._more = n.querySelector('.wmore');
    secNodes.set(g.key, n);
  }
  const first = g.items[0];
  n._pill.textContent = pillText(first);
  n._count.textContent = g.items.length + (g.items.length === 1 ? ' screenshot' : ' screenshots');
  n._when.textContent = ago(first.t); n._when.dataset.t = first.t;
  return n;
}

function refreshAgent({top = false} = {}) {
  const prev = byId.get(S.sel);
  S.list = applyFilters(FA);
  S.groups = []; S.groupOf = new Map();
  for (const it of S.list) {
    let g = S.groupOf.get(it.key);
    if (!g) { g = {key: it.key, items: []}; S.groupOf.set(it.key, g); S.groups.push(g); }
    g.items.push(it);
  }
  if (top || !S.list.some(it => it.id === S.sel)) {
    // Keep the selection at the same point in time when its item goes away.
    const t = !top && prev ? prev.t : Infinity;
    const next = S.list.find(it => it.t <= t) || S.list[S.list.length - 1];
    S.sel = next ? next.id : null;
  }
  E.vAgent.classList.toggle('one-wt', !!FA.worktree);
  renderSections();
  renderChips(FA, S.list.length, S.groups.length);
  renderEmpty(FA, S.list.length);
  if (top) E.vAgent.scrollTop = 0;
}

// Each worktree shows two rows until its "Show all" is clicked.
function renderSections() {
  cols = computeCols();
  const cap = FA.worktree ? Infinity : cols * 2;
  E.sections.replaceChildren(...S.groups.map(g => {
    const n = secNode(g), open = S.open.has(g.key);
    n._grid.replaceChildren(...(open ? g.items : g.items.slice(0, cap)).map(acardNode));
    n._more.hidden = g.items.length <= cap;
    n._more.textContent = open ? 'Show less' : `Show all ${g.items.length}`;
    return n;
  }));
  for (const [id, n] of acards) if (!byId.has(id)) { io.unobserve(n); acards.delete(id); }
  for (const key of secNodes.keys()) if (!S.groupOf.has(key)) secNodes.delete(key);
  selACard = null;
  markACard();
}

// Scroll `view` to show `node` with room around it, so the next row peeks in
// and the first row of a worktree brings its header (`top`) along. Smooth for
// a single press, instant while presses come faster than a smooth scroll ends.
let revealAt = 0;
function reveal(view, node, top = node) {
  const v = view.getBoundingClientRect(), b = node.getBoundingClientRect().bottom, t = top.getBoundingClientRect().top;
  const room = Math.min(72, v.height / 6);
  let d = 0;
  if (t < v.top + room) d = t - v.top - room;
  else if (b > v.bottom - room) d = Math.min(b - v.bottom + room, t - v.top - room);
  if (Math.abs(d) < 1) return;
  const now = performance.now(), quick = reduceMotion.matches || now - revealAt < 400;
  revealAt = now;
  view.scrollTo({top: view.scrollTop + d, behavior: quick ? 'instant' : 'smooth'});
}
const inFirstRow = n => Math.abs(n.parentNode.firstElementChild.getBoundingClientRect().top - n.getBoundingClientRect().top) < 4;

let selACard = null;
function markACard(scroll) {
  const n = S.sel ? acards.get(S.sel) : null;
  if (n && !n.isConnected) {
    // The selection is past its section's two rows: open the section.
    const it = byId.get(S.sel);
    if (it && S.groupOf.has(it.key) && !S.open.has(it.key)) { S.open.add(it.key); renderSections(); markACard(scroll); }
    return;
  }
  if (selACard !== n) { selACard && selACard.classList.remove('sel'); n && n.classList.add('sel'); selACard = n; }
  if (n && scroll) reveal(E.vAgent, n, inFirstRow(n) ? n.closest('.wsec') : n);
}

// The card next to `current` on screen, across sections.
function spatial(container, current, dir, cards = '.acard') {
  const nodes = [...container.querySelectorAll(cards)];
  if (!nodes.length) return null;
  if (!current || !current.isConnected) return nodes[0];
  if (dir === 'left' || dir === 'right') return nodes[nodes.indexOf(current) + (dir === 'right' ? 1 : -1)] || null;
  const r = current.getBoundingClientRect(), cx = r.left + r.width / 2, cands = [];
  for (const n of nodes) {
    const b = n.getBoundingClientRect();
    if (dir === 'down' ? b.top > r.top + 4 : b.top < r.top - 4) cands.push([n, b]);
  }
  if (!cands.length) return null;
  const tops = cands.map(c => c[1].top), row = dir === 'down' ? Math.min(...tops) : Math.max(...tops);
  let best = null, bd = Infinity;
  for (const [n, b] of cands) {
    if (Math.abs(b.top - row) > 4) continue;
    const d = Math.abs(b.left + b.width / 2 - cx);
    if (d < bd) { bd = d; best = n; }
  }
  return best;
}
function moveAgent(dir) {
  const n = spatial(E.sections, acards.get(S.sel), dir);
  if (n) { S.sel = n.dataset.id; markACard(true); }
}

// { / }: the first card of this worktree, or of the previous / next one.
function sectionStep(dir) {
  const it = byId.get(S.sel); if (!it) return;
  const i = S.groups.findIndex(g => g.key === it.key);
  const g = dir < 0 && S.groups[i].items[0] !== it ? S.groups[i] : S.groups[i + dir];
  if (g) { S.sel = g.items[0].id; markACard(true); }
}

const gridCols = grid => getComputedStyle(grid).gridTemplateColumns.split(' ').length;
// 0 / $: the first / last card in `card`'s row.
function rowEdge(card, last) {
  if (!card || !card.isConnected) return null;
  const all = [...card.parentNode.children], i = all.indexOf(card), c = gridCols(card.parentNode);
  return all[Math.min(i - i % c + (last ? c - 1 : 0), all.length - 1)];
}

async function deleteAgent(it) {
  if (!it) return;
  if (!await ask(`Delete “${it.title}”?`, 'Delete')) return;
  try {
    await api('DELETE', '/api/item/' + it.id);
    const vi = S.viewer ? viewList().indexOf(it) : -1;
    S.data.agent = S.data.agent.filter(x => x.id !== it.id);
    byId.delete(it.id); buildFilters(FA); refreshAgent();
    if (S.viewer && S.viewer.tab === 'agent') {
      const g = S.groupOf.get(it.key), next = g && g.items[Math.min(vi, g.items.length - 1)];
      if (next) { S.viewer.id = next.id; renderViewer(); } else closeViewer();
    }
    toast('Deleted');
  } catch (e) { toast('Could not delete: ' + e.message); }
}

/* ---------------------------------------------------------- inbox grid */

const cardNodes = new Map();
function fillCard(n, it) {
  n.classList.toggle('pending', !!it.pending);
  n.querySelector('.lbl').textContent = it.label || '·';
  const note = n.querySelector('.cnote');
  if (note) { note.textContent = it.note || 'Add a note'; note.classList.toggle('unset', !it.note); }
  const tm = n.querySelector('.ctime');
  tm.textContent = ago(it.t); tm.dataset.t = it.t; tm.title = full(it.t);
  const img = n.querySelector('img'), s = thumbOf(it) || srcOf(it);
  if (s && img.getAttribute('src') !== s) img.src = s;
}
function cardNode(it) {
  let n = cardNodes.get(it.id);
  if (!n) {
    n = document.createElement('div');
    n.className = 'card' + (it.pending ? ' enter' : '');
    n.dataset.id = it.id;
    n.innerHTML = '<div class="cimg"><img alt="" decoding="async" draggable="false"></div><div class="cfoot"><span class="lbl"></span><span class="cnote"></span><span class="ctime"></span></div><button class="chint" tabindex="-1">Copy prompt</button>';
    cardNodes.set(it.id, n);
    io.observe(n);
  }
  fillCard(n, it);
  return n;
}
function renderInbox() {
  const items = S.data.inbox;
  E.grid.replaceChildren(...items.map(cardNode));
  for (const [id, n] of cardNodes) if (!items.some(i => i.id === id)) { io.unobserve(n); cardNodes.delete(id); }
  E.vInbox.classList.toggle('is-empty', !items.length);
  if (!items.some(i => i.id === S.inSel)) S.inSel = items[0] ? items[0].id : null;
  selCard = null;
  markCard();
  E.clearWrap.style.visibility = items.some(i => !i.pending) ? '' : 'hidden';
}
let selCard = null;
function markCard(scroll) {
  const n = S.inSel ? cardNodes.get(S.inSel) : null;
  if (selCard !== n) { selCard && selCard.classList.remove('sel'); n && n.classList.add('sel'); selCard = n; }
  if (n && scroll) reveal(E.vInbox, n, inFirstRow(n) ? E.paste : n);
}
const inboxItem = id => S.data.inbox.find(i => i.id === id);
function moveInbox(delta) {
  const items = S.data.inbox; if (!items.length) return;
  const i = Math.max(0, items.findIndex(x => x.id === S.inSel)), j = i + delta;
  if (j < 0 || j >= items.length) return;
  S.inSel = items[j].id; markCard(true);
}

// What goes on the clipboard: a line ready to paste into an agent's prompt.
function promptFor(items) {
  const labels = items.map(i => i.label), paths = items.map(i => i.path).join(', ');
  const which = labels.length === 1 ? 'screenshot ' + labels[0]
    : 'screenshots ' + labels.slice(0, -1).join(', ') + ' and ' + labels[labels.length - 1];
  return `Use the screenshot-inbox skill and look at ${which} (${paths})`;
}
async function copyRef(it) {
  if (!it || it.pending) return;
  const ok = await copyText(promptFor([it]));
  toast(ok ? `Copied the prompt for screenshot ${it.label}` : 'Could not copy');
  const n = cardNodes.get(it.id);
  if (n && ok) { n.classList.remove('copied'); void n.offsetWidth; n.classList.add('copied'); }
}
async function copyPath(it) {
  if (!it) return;
  toast(await copyText(it.path) ? 'Copied path' : 'Could not copy');
}

function editNote(it) {
  const n = cardNodes.get(it.id); if (!n || it.pending) return;
  const span = n.querySelector('.cnote'); if (!span) return;
  const inp = document.createElement('input');
  inp.className = 'note-in'; inp.value = it.note || ''; inp.maxLength = 500;
  inp.placeholder = 'Note for the agent'; inp.spellcheck = false;
  span.replaceWith(inp); inp.focus();
  let done = false;
  const finish = async save => {
    if (done) return; done = true;
    inp.replaceWith(span);
    const v = inp.value.trim();
    if (save && v !== (it.note || '')) {
      it.note = v; fillCard(n, it);
      try { await api('POST', `/api/item/${it.id}/note`, JSON.stringify({note: v}), {'Content-Type': 'application/json'}); }
      catch (e) { toast('Could not save the note: ' + e.message); }
    }
  };
  inp.addEventListener('keydown', e => {
    e.stopPropagation();
    if (e.key === 'Enter') { e.preventDefault(); finish(true); }
    else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
  });
  inp.addEventListener('blur', () => finish(true));
  inp.addEventListener('click', e => e.stopPropagation());
}

async function deleteInbox(it) {
  if (!it || it.pending) return;
  if (!await ask(`Delete screenshot ${it.label}?`, 'Delete')) return;
  try {
    await api('DELETE', '/api/item/' + it.id);
    const i = S.data.inbox.indexOf(it);
    S.data.inbox = S.data.inbox.filter(x => x !== it);
    const next = S.data.inbox[Math.min(i, S.data.inbox.length - 1)];
    S.inSel = next ? next.id : null;
    renderInbox();
    if (S.viewer && S.viewer.tab === 'inbox') { if (next) { S.viewer.id = next.id; renderViewer(); } else closeViewer(); }
    toast(`Deleted ${it.label}`);
  } catch (e) { toast('Could not delete: ' + e.message); }
}

/* uploads */
let seq = 0, chain = Promise.resolve();
const OK_TYPES = /^image\/(png|jpeg|gif|webp)$/;
function addFiles(files) {
  const imgs = [...files].filter(f => OK_TYPES.test(f.type));
  if (!imgs.length) { if (files.length) toast('Only PNG, JPEG, GIF and WebP images'); return; }
  if (S.viewer) closeViewer();
  setTab('inbox');
  // Everything pasted at once shares one prompt, copied when the last is in.
  const batch = {items: [], left: imgs.length};
  for (const f of imgs) {
    const tmp = {id: 'tmp' + (++seq), pending: true, label: '', note: '', t: Date.now(), w: 0, h: 0, src: '', thumb: null};
    localSrc.set(tmp.id, URL.createObjectURL(f));
    S.data.inbox.unshift(tmp);
    S.inSel = tmp.id;
    S.uploading++;
    chain = chain.then(() => upload(f, tmp, batch));
  }
  renderInbox(); markCard(true);
}
async function batchDone(batch) {
  if (--batch.left > 0 || !batch.items.length) return;
  const labels = batch.items.map(i => i.label).join(', ');
  const ok = await copyText(promptFor(batch.items));
  pasted(labels, ok);
}
async function upload(file, tmp, batch) {
  try {
    const r = await fetch('/api/inbox', {method: 'POST', headers: {...W, 'Content-Type': file.type}, body: file});
    if (!r.ok) { let m = r.statusText; try { m = (await r.json()).error || m; } catch {} throw new Error(m); }
    const it = await r.json();
    it.w = it.width || 0; it.h = it.height || 0;
    localSrc.set(it.id, localSrc.get(tmp.id)); localSrc.delete(tmp.id);
    const n = cardNodes.get(tmp.id); if (n) { cardNodes.delete(tmp.id); cardNodes.set(it.id, n); n.dataset.id = it.id; }
    const i = S.data.inbox.indexOf(tmp);
    if (i >= 0) S.data.inbox[i] = it; else S.data.inbox.unshift(it);
    byId.set(it.id, it);
    if (S.inSel === tmp.id) S.inSel = it.id;
    renderInbox();
    batch.items.push(it);
    makeThumb(it, file).catch(() => {});
  } catch (e) {
    const url = localSrc.get(tmp.id); if (url) URL.revokeObjectURL(url);
    localSrc.delete(tmp.id);
    S.data.inbox = S.data.inbox.filter(x => x !== tmp);
    renderInbox();
    toast('Upload failed: ' + e.message);
  } finally {
    S.uploading--;
    batchDone(batch);
  }
}

/* the paste box */
let pastedTimer = 0;
function renderPasteBox() {
  E.paste.classList.toggle('ready', document.hasFocus());
  if (E.paste.classList.contains('got')) return;
  E.pasteTitle.textContent = 'Paste a screenshot';
  E.pasteSub.innerHTML = `${kbd(MOD)}${kbd('V')}<span>or click here</span><span class="sep">·</span><span>drop an image</span><span class="sep">·</span><button id="pick" tabindex="-1">choose a file</button>`;
}
function pasted(labels, copied) {
  E.paste.classList.add('got');
  const many = labels.includes(',');
  E.pasteTitle.innerHTML = `Added screenshot${many ? 's' : ''} <b>${esc(labels)}</b>`
    + (copied ? ' <span class="pasted-note">— prompt copied, paste it to your agent</span>' : ' <span class="pasted-note">— click it to copy the prompt</span>');
  clearTimeout(pastedTimer);
  pastedTimer = setTimeout(() => { E.paste.classList.remove('got'); renderPasteBox(); }, 3200);
}
async function pasteFromClipboard() {
  if (!navigator.clipboard || !navigator.clipboard.read) { toast(`Press ${MOD}V to paste`); return; }
  let items;
  try { items = await navigator.clipboard.read(); }
  catch { toast(`Clipboard access was blocked — press ${MOD}V instead`); return; }
  const files = [];
  for (const item of items) {
    const type = item.types.find(t => OK_TYPES.test(t));
    if (type) files.push(new File([await item.getType(type)], 'clipboard.' + type.split('/')[1], {type}));
  }
  if (files.length) addFiles(files); else toast('No image on the clipboard — copy a screenshot first');
}

function startClear() {
  const n = S.data.inbox.filter(i => !i.pending).length;
  if (!n) return;
  S.clearing = true;
  E.clearWrap.innerHTML = `<span class="q">Clear ${n} screenshot${n > 1 ? 's' : ''}? Labels restart at A.</span><button class="btn danger" id="clear-yes">Clear</button><button class="btn" id="clear-no">Cancel</button>`;
  $('clear-yes').onclick = doClear;
  $('clear-no').onclick = endClear;
  clearTimeout(startClear.t); startClear.t = setTimeout(endClear, 8000);
}
function endClear() {
  S.clearing = false; clearTimeout(startClear.t);
  E.clearWrap.innerHTML = '<button class="btn" id="clear">Clear<span class="lg"> inbox</span></button>';
  $('clear').onclick = startClear;
}
async function doClear() {
  endClear();
  try {
    const r = await api('POST', '/api/inbox/clear');
    S.data.inbox = S.data.inbox.filter(i => i.pending);
    renderInbox();
    toast(`Cleared ${r.cleared} — next paste is A`);
  } catch (e) { toast('Could not clear: ' + e.message); }
}

/* ------------------------------------------------------- feedback grid */

const fNodes = new Map();
const PIN_MARK = {done: '✓', question: '?'};
function pinCounts(it) {
  const n = k => it.pins.filter(p => p.status === k).length;
  return {done: n('done'), question: n('question'), open: n('open')};
}
function statusHtml(it) {
  if (!it.pins.length) return `${it.shapes} drawing${it.shapes === 1 ? '' : 's'}`;
  const c = pinCounts(it), bits = [];
  if (c.done) bits.push(`<span class="done">${c.done} ✓</span>`);
  if (c.question) bits.push(`<span class="question">${c.question} ?</span>`);
  if (c.open) bits.push(`${c.open} open`);
  return bits.join(' · ');
}
const pageOf = it => (it.url || it.origin || '').replace(/^https?:\/\//, '');
function fSummary(it) {
  const n = it.pins.length, first = it.note || (it.pins.find(p => p.note) || {}).note || '';
  return (n ? `${n} pin${n === 1 ? '' : 's'}` : 'no pins') + (first ? ' — ' + first : '');
}
function fillFCard(n, it) {
  n.querySelector('.lbl').textContent = it.label;
  n.querySelector('.fnote').textContent = fSummary(it);
  n.querySelector('.fst').innerHTML = statusHtml(it);
  const url = n.querySelector('.furl');
  url.textContent = pageOf(it);
  url.title = it.url;
  const tm = n.querySelector('.ctime');
  tm.textContent = ago(it.t); tm.dataset.t = it.t; tm.title = full(it.t);
  const img = n.querySelector('img'), s = it.thumb || it.src || '';
  img.hidden = !s; n.querySelector('.noshot').hidden = !!s;
  if (s && img.getAttribute('src') !== s) img.src = s;
}
function fCardNode(it) {
  let n = fNodes.get(it.id);
  if (!n) {
    n = document.createElement('div');
    n.className = 'card fcard';
    n.dataset.id = it.id;
    n.innerHTML = '<div class="cimg"><img alt="" decoding="async" draggable="false"><span class="noshot">No screenshot</span></div><div class="cfoot"><span class="lbl"></span><span class="fnote"></span><span class="ctime"></span></div><div class="fpage"><span class="furl"></span><span class="fst"></span></div><button class="chint" tabindex="-1">Copy prompt</button>';
    fNodes.set(it.id, n);
    io.observe(n);
  }
  fillFCard(n, it);
  return n;
}
// "repo / worktree" for a batch, whatever the agent tab is filtered to.
const fWhere = it => it.project ? it.project + (it.worktree ? ' / ' + it.worktree : '') : 'No git checkout';
const fHome = it => it.toplevel || it.root || '';
const fPillHtml = it => `<span class="wpill" style="--h:${hue(it.key)}" title="${esc(fHome(it))}">${esc(fWhere(it))}</span>`;
// One section per worktree, the one with the newest batch first; its pill
// filters the tab to that worktree.
function fSection(items) {
  const first = items[0], n = document.createElement('section');
  const open = items.reduce((k, it) => k + it.pins.filter(p => p.status !== 'done').length, 0);
  n.className = 'wsec'; n.dataset.key = first.key;
  n.innerHTML = `<header class="whead"><button class="wpill" data-key="${esc(first.key)}" style="--h:${hue(first.key)}" title="${esc(fHome(first))}">${esc(fWhere(first))}</button>`
    + (first.branch && first.branch !== first.worktree ? `<span class="wbranch">${esc(first.branch)}</span>` : '')
    + `<span class="wcount">${items.length} batch${items.length === 1 ? '' : 'es'}${open ? ` · ${open} open pin${open === 1 ? '' : 's'}` : ''}</span>`
    + `<span class="wwhen">latest <span data-t="${first.t}">${ago(first.t)}</span></span></header><div class="grid"></div>`;
  n.querySelector('.grid').replaceChildren(...items.map(fCardNode));
  return n;
}
function renderFeedback({top = false} = {}) {
  const groups = new Map();
  for (const it of applyFilters(FF)) {
    if (!groups.has(it.key)) groups.set(it.key, []);
    groups.get(it.key).push(it);
  }
  S.fList = [...groups.values()].flat();
  const items = S.fList;
  E.fgrid.replaceChildren(...[...groups.values()].map(fSection));
  for (const [id, n] of fNodes) if (!items.some(i => i.id === id)) { io.unobserve(n); fNodes.delete(id); }
  renderChips(FF, items.length, groups.size);
  renderEmpty(FF, items.length);
  if (top || !items.some(i => i.id === S.fSel)) S.fSel = items[0] ? items[0].id : null;
  selFCard = null;
  markFCard();
  if (top) E.vFeedback.scrollTop = 0;
  E.fClearWrap.style.visibility = S.data.feedback.length ? '' : 'hidden';
}
let selFCard = null;
function markFCard(scroll) {
  const n = S.fSel ? fNodes.get(S.fSel) : null;
  if (selFCard !== n) { selFCard && selFCard.classList.remove('sel'); n && n.classList.add('sel'); selFCard = n; }
  if (n && scroll) reveal(E.vFeedback, n, inFirstRow(n) ? n.closest('.wsec') : n);
}
const fItem = id => S.data.feedback.find(i => i.id === id);
function moveFeedback(dir) {
  const n = spatial(E.fgrid, fNodes.get(S.fSel), dir, '.fcard');
  if (n) { S.fSel = n.dataset.id; markFCard(true); }
}
// The same line the overlay copies after Send.
const fPrompt = it => `Use the screenshot-inbox skill and address feedback ${it.label} (${it.path})`;
async function copyFPrompt(it) {
  if (!it) return;
  const ok = await copyText(fPrompt(it));
  toast(ok ? `Copied the prompt for feedback ${it.label}` : 'Could not copy');
  const n = fNodes.get(it.id);
  if (n && ok) { n.classList.remove('copied'); void n.offsetWidth; n.classList.add('copied'); }
}
async function deleteFeedback(it) {
  if (!it) return;
  if (!await ask(`Delete feedback ${it.label}?`, 'Delete')) return;
  try {
    await api('DELETE', '/api/item/' + it.id);
    const i = S.fList.indexOf(it), rest = S.fList.filter(x => x !== it);
    S.data.feedback = S.data.feedback.filter(x => x !== it);
    byId.delete(it.id);
    const next = rest[Math.min(i, rest.length - 1)];
    S.fSel = next ? next.id : null;
    buildFilters(FF); renderFeedback();
    if (S.viewer && S.viewer.tab === 'feedback') { if (next) { S.viewer.id = next.id; renderViewer(); } else closeViewer(); }
    toast(`Deleted ${it.label}`);
  } catch (e) { toast('Could not delete: ' + e.message); }
}
function startFClear() {
  const n = S.data.feedback.length;
  if (!n) return;
  S.fClearing = true;
  E.fClearWrap.innerHTML = `<span class="q">Clear ${n > S.fList.length ? 'all ' : ''}${n} batch${n > 1 ? 'es' : ''}? Labels restart at F1.</span><button class="btn danger" id="fclear-yes">Clear</button><button class="btn" id="fclear-no">Cancel</button>`;
  $('fclear-yes').onclick = doFClear;
  $('fclear-no').onclick = endFClear;
  clearTimeout(startFClear.t); startFClear.t = setTimeout(endFClear, 8000);
}
function endFClear() {
  S.fClearing = false; clearTimeout(startFClear.t);
  E.fClearWrap.innerHTML = '<button class="btn" id="fclear">Clear<span class="lg"> feedback</span></button>';
  $('fclear').onclick = startFClear;
}
async function doFClear() {
  endFClear();
  try {
    const r = await api('POST', '/api/feedback/clear');
    S.data.feedback = [];
    buildFilters(FF); renderFeedback();
    toast(`Cleared ${r.cleared} — next batch is F1`);
  } catch (e) { toast('Could not clear: ' + e.message); }
}

const FF = filterBar('feedback', {
  items: () => S.data.feedback, render: renderFeedback,
  view: E.vFeedback, none: E.fEmpty, nomatch: E.fNomatch,
  time: 'any', placeholder: 'Search notes, pages, worktrees…',
  noun: ['batch', 'batches'], group: 'worktree', sub: 'worktrees', subOf: it => it.worktree || '(no worktree)',
  // Open: a pin not done yet, or only drawings. A batch can be both open and
  // have questions.
  statuses: [
    ['open', 'Open', 'open batches', it => !it.pins.length || it.pins.some(p => p.status === 'open')],
    ['question', 'Questions', 'batches with questions', it => it.pins.some(p => p.status === 'question')],
    ['done', 'Done', 'batches with every pin done', it => it.pins.length > 0 && it.pins.every(p => p.status === 'done')],
  ],
});

/* ----------------------------------------------------- whiteboard grid */

// Reports the whiteboard skill wrote, one section per repo. A card opens the
// report, served by this server so its Ask buttons reach the agent.
const WB_CALL = {'ready to merge': 'ready', 'changes needed': 'changes', 'insufficient evidence': 'insufficient'};
function wbQuestions(it) {
  if (!it.questions) return 'no questions';
  const answered = it.questions - it.waiting;
  return `${it.questions} question${it.questions === 1 ? '' : 's'}` + (it.waiting ? ` · <span class="waiting">${it.waiting} waiting</span>` : answered ? ' · answered' : '');
}
function wbCard(it) {
  const head = it.head + (it.head_sha && it.head_sha.slice(0, 7) !== it.head ? ' · ' + it.head_sha.slice(0, 7) : '');
  return `<a class="card wbcard" data-id="${esc(it.id)}" href="${esc(it.url)}" target="_blank" rel="noopener" title="${esc(it.tagline)}">`
    + `<div class="cimg">${it.shot ? `<img alt="" decoding="async" loading="lazy" draggable="false" src="${esc(it.shot)}">` : '<span class="noshot">No screenshot</span>'}</div>`
    + `<div class="cfoot"><span class="wbcall ${WB_CALL[it.call] || ''}">${esc(it.call || 'no verdict')}${it.risk ? ` · ${esc(it.risk)} risk` : ''}</span><span class="wbtitle">${esc(it.title)}</span></div>`
    + `<div class="fpage"><span class="furl" title="${esc(it.path)}">${esc(head)} · <span data-t="${it.t}">${ago(it.t)}</span></span><span class="fst">${wbQuestions(it)}</span></div></a>`;
}
function renderWhiteboard({top = false} = {}) {
  const items = applyFilters(FW), groups = new Map();
  for (const it of items) { if (!groups.has(it.project)) groups.set(it.project, []); groups.get(it.project).push(it); }
  E.wbgrid.innerHTML = [...groups].map(([project, list]) => `<section class="wsec"><header class="whead"><button class="wpill" data-project="${esc(project)}" style="--h:${hue(project)}" title="${esc(list[0].checkout)}">${esc(project)}</button>`
    + `<span class="wcount">${list.length} report${list.length === 1 ? '' : 's'}</span><span class="wwhen">latest <span data-t="${list[0].t}">${ago(list[0].t)}</span></span></header>`
    + `<div class="grid">${list.map(wbCard).join('')}</div></section>`).join('');
  renderChips(FW, items.length, groups.size);
  renderEmpty(FW, items.length);
  // Waiting questions count whatever the filters hide.
  const waiting = S.data.whiteboard.reduce((k, it) => k + it.waiting, 0);
  E.wbwait.innerHTML = waiting ? `<b>${waiting}</b> question${waiting === 1 ? '' : 's'} waiting for the agent` : '';
  if (top || !items.some(i => i.id === S.wbSel)) S.wbSel = items[0] ? items[0].id : null;
  markWbCard();
  if (top) E.vWhiteboard.scrollTop = 0;
}
function markWbCard(scroll) {
  for (const n of E.wbgrid.querySelectorAll('.wbcard')) n.classList.toggle('sel', n.dataset.id === S.wbSel);
  const n = [...E.wbgrid.querySelectorAll('.wbcard')].find(n => n.dataset.id === S.wbSel);
  if (n && scroll) n.scrollIntoView({block: 'nearest'});
}
function whiteboardKeys(e, key) {
  const cur = [...E.wbgrid.querySelectorAll('.wbcard')].find(n => n.dataset.id === S.wbSel);
  const dir = {ArrowRight: 'right', ArrowLeft: 'left', ArrowDown: 'down', ArrowUp: 'up'}[key];
  if (dir) { const n = spatial(E.wbgrid, cur, dir, '.wbcard'); if (n) { S.wbSel = n.dataset.id; markWbCard(true); } }
  else if ((key === 'Enter' || key === ' ') && cur) cur.click();
  else if (!filterKeys(FW, key)) return;
  e.preventDefault();
}
const FW = filterBar('whiteboard', {
  items: () => S.data.whiteboard, render: renderWhiteboard,
  view: E.vWhiteboard, none: E.wbEmpty, nomatch: E.wbNomatch,
  time: 'any', placeholder: 'Search titles, branches, verdicts…',
  noun: ['report', 'reports'], group: 'repo', sub: 'branches', subOf: it => it.head || '(no branch)',
  // The verdict on each card.
  statuses: [
    ['ready', 'Ready', 'reports ready to merge', it => WB_CALL[it.call] === 'ready'],
    ['changes', 'Changes', 'reports needing changes', it => WB_CALL[it.call] === 'changes'],
    ['insufficient', 'Insufficient', 'reports with insufficient evidence', it => WB_CALL[it.call] === 'insufficient'],
  ],
});

/* --------------------------------------------------------------- plans */

// Plans and docs agents put up for review, one section per worktree. A card
// opens the plan's review page, /plan/P<n>.
const PL_STATE = {waiting: 'waiting for you', changes: 'changes requested', approved: 'approved'};
const PL_SOURCE = {file: 'file', message: 'message', 'plan-mode': 'plan mode'};
function plCard(it) {
  const who = it.agent === 'claude' ? 'Claude' : it.agent || 'the agent';
  const ret = it.source === 'plan-mode' ? (it.hook ? `<b>${esc(who)}</b> is waiting in plan mode` : 'answered through the plan-mode hook')
    : it.status === 'changes' ? `<b>${esc(who)}</b> is revising` : it.status === 'approved' ? 'approved as a new turn' : `<b>${esc(who)}</b> · notes go back as a new turn`;
  const src = it.source === 'plan-mode' ? '<span>ExitPlanMode</span>' : it.source === 'file' ? `<code title="${esc(it.source_name)}">${esc(it.source_name)}</code>` : '<span>the agent\'s message</span>';
  return `<a class="plcard${it.status === 'waiting' ? ' waiting' : ''}" data-id="${esc(it.id)}" href="${esc(it.url)}">`
    + `<div class="plrow"><span class="pllabel">${esc(it.label)}</span><span class="plst ${it.status}">${PL_STATE[it.status]}</span>`
    + `<span class="plver">v${it.v}${it.notes_before ? ` · ${it.notes_before} note${it.notes_before === 1 ? '' : 's'} on v${it.v - 1}` : ''}</span>`
    + (it.gate && it.status !== 'approved' ? '<span class="plst held">edits held</span>' : '')
    + `<span class="pltime" data-t="${it.t}">${ago(it.t)}</span></div>`
    + `<div class="pltitle">${esc(it.title)}</div>`
    + `<div class="plsrc"><span class="s${it.source === 'plan-mode' ? ' pm' : ''}">${PL_SOURCE[it.source] || esc(it.source)}</span>${src}</div>`
    + (it.thumb ? `<div class="plthumb"><img src="${esc(it.thumb)}" alt="" loading="lazy"></div>` : '')
    + (it.picture ? plPicture(it.picture) : `<div class="plex">${esc(it.excerpt)}</div>`)
    + `<div class="plfoot"><span class="plvers">${it.decisions.map(d => `<i class="${d}"></i>`).join('')}</span><span class="ret">${ret}</span>${it.status === 'waiting' ? '<span class="go">Review ↵</span>' : ''}</div></a>`;
}
// A plan with a whiteboard block: its goal, and what waits in its picture.
function plPicture(p) {
  const n = (k, one, many) => `${k} ${k === 1 ? one : many}`;
  return `<div class="plex plgoal">${esc(p.goal)}</div><div class="plchips">`
    + (p.questions ? `<span class="q">${n(p.questions, 'question', 'questions')}</span>` : '')
    + (p.risks ? `<span class="r ${esc(p.top_risk)}">${n(p.risks, 'risk', 'risks')}${p.top_risk ? ` · top ${esc(p.top_risk)}` : ''}</span>` : '')
    + (p.steps ? `<span>${n(p.steps, 'step', 'steps')}</span>` : '') + (p.files ? `<span>${n(p.files, 'file', 'files')}</span>` : '')
    + '<span class="pic">picture</span></div>';
}
function renderPlans({top = false} = {}) {
  const items = S.plList = applyFilters(FP), groups = new Map();
  for (const it of items) { if (!groups.has(it.key)) groups.set(it.key, []); groups.get(it.key).push(it); }
  E.plgrid.innerHTML = [...groups].map(([key, list]) => `<section class="wsec"><header class="whead"><button class="wpill" data-key="${esc(key)}" style="--h:${hue(key)}" title="${esc(list[0].toplevel)}">${esc(list[0].project ? list[0].project + (list[0].worktree ? ' / ' + list[0].worktree : '') : NO_GIT)}</button>`
    + `<span class="wcount">${list.length} plan${list.length === 1 ? '' : 's'}</span><span class="wwhen">latest <span data-t="${list[0].t}">${ago(list[0].t)}</span></span></header>`
    + `<div class="plgrid">${list.map(plCard).join('')}</div></section>`).join('');
  renderChips(FP, items.length, groups.size);
  renderEmpty(FP, items.length);
  E.plClearWrap.style.visibility = S.data.plans.length ? '' : 'hidden';
  // The tab's dot and the count of waiting plans ignore the filters.
  const waiting = S.data.plans.filter(i => i.status === 'waiting').length;
  E.plwait.innerHTML = waiting ? `<b>${waiting}</b> plan${waiting === 1 ? '' : 's'} waiting for you` : '';
  const tab = E.tabs.find(b => b.dataset.tab === 'plans');
  if (tab) tab.classList.toggle('dot', waiting > 0);
  if (top || !items.some(i => i.id === S.plSel)) S.plSel = items[0] ? items[0].id : null;
  markPlCard();
  if (top) E.vPlans.scrollTop = 0;
}
// Clear plans asks in place, like Clear feedback; numbers keep counting.
function startPlClear() {
  const n = S.data.plans.length, w = S.data.plans.filter(i => i.status === 'waiting').length;
  if (!n) return;
  S.plClearing = true;
  E.plClearWrap.innerHTML = `<span class="q">Clear ${n > S.plList.length ? 'all ' : ''}${n} plan${n > 1 ? 's' : ''}?${w ? ` ${w} still wait${w > 1 ? '' : 's'} for you.` : ''}</span><button class="btn danger" id="plclear-yes">Clear</button><button class="btn" id="plclear-no">Cancel</button>`;
  $('plclear-yes').onclick = doPlClear;
  $('plclear-no').onclick = endPlClear;
  clearTimeout(startPlClear.t); startPlClear.t = setTimeout(endPlClear, 8000);
}
function endPlClear() {
  S.plClearing = false; clearTimeout(startPlClear.t);
  E.plClearWrap.innerHTML = '<button class="btn" id="plclear">Clear<span class="lg"> plans</span></button>';
  $('plclear').onclick = startPlClear;
}
async function doPlClear() {
  endPlClear();
  try {
    const r = await api('POST', '/api/plans/clear');
    S.data.plans = [];
    buildFilters(FP); renderPlans();
    toast(`Cleared ${r.cleared} — next plan is ${r.next}`);
  } catch (e) { toast('Could not clear: ' + e.message); }
}
function markPlCard(scroll) {
  const cards = [...E.plgrid.querySelectorAll('.plcard')];
  for (const n of cards) n.classList.toggle('sel', n.dataset.id === S.plSel);
  const n = cards.find(n => n.dataset.id === S.plSel);
  if (n && scroll) n.scrollIntoView({block: 'nearest'});
}
function plansKeys(e, key) {
  const cur = [...E.plgrid.querySelectorAll('.plcard')].find(n => n.dataset.id === S.plSel);
  const dir = {ArrowRight: 'right', ArrowLeft: 'left', ArrowDown: 'down', ArrowUp: 'up'}[key];
  if (dir) { const n = spatial(E.plgrid, cur, dir, '.plcard'); if (n) { S.plSel = n.dataset.id; markPlCard(true); } }
  else if ((key === 'Enter' || key === ' ') && cur) cur.click();
  else if (!filterKeys(FP, key)) return;
  e.preventDefault();
}
const FP = filterBar('plans', {
  items: () => S.data.plans, render: renderPlans,
  view: E.vPlans, none: E.plEmpty, nomatch: E.plNomatch,
  time: 'any', placeholder: 'Search titles, files, worktrees…',
  noun: ['plan', 'plans'], group: 'worktree', sub: 'worktrees', subOf: it => it.worktree || '(no worktree)',
  statuses: [
    ['waiting', 'Waiting', 'plans waiting for you', it => it.status === 'waiting'],
    ['changes', 'Changes', 'plans with changes requested', it => it.status === 'changes'],
    ['approved', 'Approved', 'approved plans', it => it.status === 'approved'],
  ],
});

/* ----------------------------------------------------------- zoom view */

// Previous / next stay inside the worktree the zoom view is showing.
function viewList() {
  const v = S.viewer; if (!v) return [];
  if (v.tab === 'inbox') return S.data.inbox.filter(i => !i.pending);
  if (v.tab === 'feedback') return S.fList;
  const it = byId.get(v.id), g = it && S.groupOf.get(it.key);
  return g ? g.items : [];
}

function openViewer(tab, id) {
  S.viewer = {tab, id};
  S.fit = true;
  setExpanded(false);
  E.viewer.classList.toggle('agent', tab !== 'inbox');
  E.viewer.classList.remove('off');
  renderViewer();
}
function closeViewer() {
  const v = S.viewer; if (!v) return;
  S.viewer = null; E.vimg._want = null;
  setExpanded(false);
  E.viewer.classList.add('off');
  if (v.tab === 'agent') { S.sel = v.id; markACard(true); if (S.tab === 'agent') history.replaceState(null, '', '#a'); }
  else if (v.tab === 'feedback') { S.fSel = v.id; markFCard(true); }
  else { S.inSel = v.id; markCard(true); }
}

let flashPill = false;
function agentCaption(it, i, n) {
  const fresh = viewList().filter(x => x.t > it.t && S.fresh.has(x.id)).length;
  return `<div class="cap-row"><span class="kind ${it.kind}">${kindLabel(it)}</span><span class="title">${esc(it.title)}</span>${pillHtml(it, flashPill ? ' flash' : '')}`
    + (it.group_size > 1 ? `<span class="grp">${it.group_index + 1}/${it.group_size} · ${esc(it.source_name)}</span>` : '')
    + `<span class="spacer"></span>`
    + (fresh && i > 0 ? `<button class="newpill" data-act="newest">${fresh} new ${kbd('Home')}</button>` : '')
    + `<span class="when" title="${esc(ago(it.t) + ' · ' + full(it.t))}">${clock(it.t)}</span><span class="pos">${i + 1} / ${n}</span></div>`
    + `<div class="desc${it.description ? ' more' : ''}" data-act="details">${esc(it.description || '')}</div>`
    + `<div class="meta">${metaHtml(it)}</div>`;
}
function inboxCaption(it, i, n) {
  return `<div class="cap-row"><span class="lbl">${esc(it.label)}</span><span class="vnote">${esc(it.note || '')}</span><span class="spacer"></span>`
    + `<span class="vpath">${esc(it.path || '')}</span><span class="when" data-t="${it.t}">${ago(it.t)}</span><span class="pos">${i + 1} / ${n}</span></div>`;
}
function feedbackCaption(it, i, n) {
  const pins = it.pins.map(p => `${p.n}${PIN_MARK[p.status] || ''} ${p.note || '(no note)'}`).join('  ·  ');
  return `<div class="cap-row"><span class="lbl">${esc(it.label)}</span><span class="title">${esc(it.title || pageOf(it))}</span>`
    + fPillHtml(it)
    + `<span class="fst">${statusHtml(it)}</span><span class="spacer"></span>`
    + `<span class="when" data-t="${it.t}">${ago(it.t)}</span><span class="pos">${i + 1} / ${n}</span></div>`
    + `<div class="desc more" data-act="details">${esc(it.note ? it.note + '  ·  ' + pins : pins || 'Drawings only')}</div>`
    + `<div class="meta"><a href="${esc(it.url)}" target="_blank" rel="noreferrer">${esc(it.url)}</a><span>${esc(captureWords(it))}</span></div>`;
}
const captureWords = it => ({'display-media': 'tab capture', 'modern-screenshot': 'page render (modern-screenshot)', html2canvas: 'page render (html2canvas)'})[it.capture] || 'no screenshot';
// The conversation about a pin, oldest first; older batches have only the
// agent's last reply.
function pinThreadHtml(p) {
  const thread = p.thread && p.thread.length ? p.thread : (p.reply ? [{from: 'agent', text: p.reply}] : []);
  if (!thread.length) return `<span class="preply">${p.status === 'open' ? '' : esc(p.status)}</span>`;
  const last = thread[thread.length - 1];
  return '<div class="pthread">'
    + thread.map(m => {
      const t = Date.parse(m.at || '');
      return `<div class="pmsg ${m.from === 'user' ? 'user' : 'agent'}"><b>${m.from === 'user' ? 'You' : 'Agent'}${isFinite(t) ? ` · <span data-t="${t}">${ago(t)}</span>` : ''}</b>${esc(m.text)}</div>`;
    }).join('')
    + (last.from === 'user' && p.status === 'open' ? '<span class="pwait">Waiting for the agent</span>' : '')
    + '</div>';
}
function feedbackDetails(it) {
  const pins = it.pins.map(p => `<li><span class="n ${p.status}">${p.n}</span><span class="pnote">${esc(p.note || '(no note)')}</span>`
    + `<span class="psrc">${esc(p.source || p.selector || '')}</span>`
    + pinThreadHtml(p) + '</li>').join('');
  return `<h3>Feedback ${esc(it.label)} · ${esc(it.title || pageOf(it))}</h3>${it.note ? `<p>${esc(it.note)}</p>` : ''}`
    + (pins ? `<ol class="fpins">${pins}</ol>` : `<p>No pins; ${it.shapes} drawing${it.shapes === 1 ? '' : 's'}.</p>`)
    + `<p></p><dl><dt>Page</dt><dd>${esc(it.url)}</dd>${it.project ? `<dt>Where</dt><dd>${esc(fWhere(it))}</dd>` : ''}`
    + (it.branch ? `<dt>Branch</dt><dd class="mono">${esc(it.branch)}</dd>` : '')
    + (fHome(it) ? `<dt>Checkout</dt><dd class="mono">${esc(fHome(it))}</dd>` : '')
    + `<dt>Screenshot</dt><dd>${esc(captureWords(it))}</dd><dt>Sent</dt><dd>${esc(full(it.t))}</dd><dt>Folder</dt><dd class="mono">${esc(it.path)}</dd></dl>`;
}
function metaHtml(it) {
  const out = [];
  if (it.branch && it.branch !== it.worktree) out.push(`<span class="mono">${esc(it.branch)}</span>`);
  if (it.agent) out.push(`<span>${esc(it.agent)}</span>`);
  if (it.ref) out.push(`<span>re: screenshot ${esc(it.ref)}</span>`);
  for (const t of it.tags || []) out.push(`<span class="tag">#${esc(t)}</span>`);
  if (it.url) out.push(`<a href="${esc(it.url)}" target="_blank" rel="noreferrer">${esc(it.url)}</a>`);
  return out.join('');
}
function descxHtml(it) {
  const rows = [
    ['Kind', it.kind === 'live' ? 'Live capture' : 'Mock'],
    ['Where', it.project + (it.worktree ? ' / ' + it.worktree : '')],
    ['Branch', it.branch], ['Agent', it.agent], ['Created', full(it.t)],
    ['Size', it.w ? `${it.w} × ${it.h}` : ''], ['URL', it.url], ['In reply to', it.ref ? 'screenshot ' + it.ref : ''],
    ['Tags', (it.tags || []).join(', ')], ['Original', it.source_name], ['File', it.path],
  ].filter(r => r[1]);
  return `<h3>${esc(it.title)}</h3>${it.description ? `<p>${esc(it.description)}</p>` : ''}<dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd class="${k === 'File' || k === 'Branch' ? 'mono' : ''}">${esc(v)}</dd>`).join('')}</dl>`;
}

function renderViewer(instant) {
  const v = S.viewer; if (!v) return;
  const list = viewList(), i = list.findIndex(x => x.id === v.id), it = list[i];
  if (!it) { closeViewer(); return; }
  const agent = v.tab === 'agent';
  fitFrame(E.vstage, E.vframe, it.w, it.h, S.fit);
  E.vnone.hidden = !!srcOf(it);
  if (srcOf(it)) showImage(E.vimg, E.vph, it, instant, img => natural(it, img));
  else { E.vimg.style.visibility = 'hidden'; E.vph.hidden = true; }
  E.vprev.disabled = i <= 0;
  E.vnext.disabled = i >= list.length - 1;
  E.vcap.innerHTML = agent ? agentCaption(it, i, list.length) : v.tab === 'feedback' ? feedbackCaption(it, i, list.length) : inboxCaption(it, i, list.length);
  if (S.expanded) E.descx.innerHTML = detailsHtml(it);
  if (agent) {
    S.sel = it.id;
    const seen = i === 0 ? list.map(x => x.id) : [it.id];
    for (const id of seen) if (S.fresh.delete(id)) { const n = acards.get(id); if (n) n.classList.remove('fresh'); }
    history.replaceState(null, '', '#a/' + it.id);
  } else if (v.tab === 'feedback') S.fSel = it.id;
  else S.inSel = it.id;
  preloadAround(list, i);
  warmThumbs(list, i);
}

let rafPending = false, rafInstant = false;
function go(i, instant) {
  const list = viewList(); if (!list.length) return;
  if (i < 0 || i >= list.length) { bump(i < 0 ? -1 : 1); return; }
  if (list[i].id === S.viewer.id) return;
  S.viewer.id = list[i].id;
  setExpanded(false);
  rafInstant = instant;
  if (!rafPending) {
    rafPending = true;
    requestAnimationFrame(() => { rafPending = false; renderViewer(rafInstant); });
  }
}
const viewIndex = () => viewList().findIndex(x => x.id === S.viewer.id);

function bump(dir) {
  if (reduceMotion.matches) return;
  E.vframe.animate([{transform: 'none'}, {transform: `translateX(${dir * -7}px)`}, {transform: 'none'}], {duration: 200, easing: 'cubic-bezier(.3,.7,.4,1)'});
}

// ↑ / ↓ in the zoom view: the newest screenshot of the previous / next worktree.
function groupStep(dir) {
  const it = byId.get(S.viewer.id); if (!it) return;
  const g = S.groups[S.groups.findIndex(x => x.key === it.key) + dir];
  if (!g) { bump(dir); return; }
  S.viewer.id = g.items[0].id;
  flashPill = true;
  setExpanded(false);
  renderViewer(false);
  clearTimeout(groupStep.t);
  groupStep.t = setTimeout(() => { flashPill = false; const p = E.vcap.querySelector('.wpill'); if (p) p.classList.remove('flash'); }, 700);
}

const detailsHtml = it => (it.section === 'feedback' ? feedbackDetails(it) : descxHtml(it));
function setExpanded(v) {
  const it = S.viewer && S.viewer.tab !== 'inbox' ? byId.get(S.viewer.id) : null;
  S.expanded = v && !!it;
  if (S.expanded) E.descx.innerHTML = detailsHtml(it);
  E.descx.classList.toggle('show', S.expanded);
  E.viewer.classList.toggle('expanded', S.expanded);
}

function toggleFit() {
  S.fit = !S.fit;
  renderViewer();
  toast(S.fit ? 'Fit to window' : 'Actual size');
}

/* ------------------------------------------------------------- layout */

function relayout() {
  for (const f of BARS) fadeChips(f);
  if (computeCols() !== cols) renderSections();
  if (!S.viewer) return;
  const it = byId.get(S.viewer.id) || inboxItem(S.viewer.id);
  if (it) fitFrame(E.vstage, E.vframe, it.w, it.h, S.fit);
}
let relayoutRaf = 0;
new ResizeObserver(() => { cancelAnimationFrame(relayoutRaf); relayoutRaf = requestAnimationFrame(relayout); }).observe(document.body);

function setTab(t) {
  S.tab = t; saved.set('tab', t);
  for (const b of E.tabs) b.setAttribute('aria-selected', String(b.dataset.tab === t));
  E.vAgent.classList.toggle('off', t !== 'agent');
  E.vInbox.classList.toggle('off', t !== 'inbox');
  E.vFeedback.classList.toggle('off', t !== 'feedback');
  E.vWhiteboard.classList.toggle('off', t !== 'whiteboard');
  E.tWhiteboard.hidden = t !== 'whiteboard';
  E.vPlans.classList.toggle('off', t !== 'plans');
  E.tPlans.hidden = t !== 'plans';
  for (const f of BARS) { f.row1.hidden = f.row2.hidden = f.tab !== t; if (f.tab === t) fadeChips(f); }
  E.tInbox.hidden = t !== 'inbox';
  E.tFeedback.hidden = t !== 'feedback';
  history.replaceState(null, '', {agent: '#a', inbox: '#i', feedback: '#f', whiteboard: '#w', plans: '#p'}[t]);
  if (S.clearing && t !== 'inbox') endClear();
  if (S.fClearing && t !== 'feedback') endFClear();
  if (S.plClearing && t !== 'plans') endPlClear();
}

function fromHash(hash = location.hash) {
  const m = hash.match(/^#a\/([0-9a-f]{12})$/);
  if (m) {
    const it = S.data.agent.find(i => i.id === m[1]);
    if (!it) { setTab('agent'); return true; }
    if (!applyFilters(FA).includes(it)) {
      FA.q = FA.input.value = ''; FA.search.classList.remove('has');
      FA.project = FA.worktree = '';
      saved.set('project', ''); saved.set('worktree', '');
      buildFilters(FA);
      setTime(FA, 'any');
    }
    setTab('agent');
    S.sel = it.id; markACard(true);
    openViewer('agent', it.id);
    return true;
  }
  if (hash === '#i') { if (S.viewer) closeViewer(); setTab('inbox'); return true; }
  if (hash === '#f') { if (S.viewer) closeViewer(); setTab('feedback'); return true; }
  if (hash === '#w') { if (S.viewer) closeViewer(); setTab('whiteboard'); return true; }
  if (hash === '#p') { if (S.viewer) closeViewer(); setTab('plans'); return true; }
  if (hash.startsWith('#a')) { if (S.viewer) closeViewer(); setTab('agent'); return true; }
  return false;
}

function tickTimes() {
  for (const n of document.querySelectorAll('[data-t]')) n.textContent = ago(+n.dataset.t);
}

/* -------------------------------------------------------------- input */

function isTyping(t) { return t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.isContentEditable); }

// Vim keys: gg and G stand for Home and End, y for c. The first g waits for a second.
let gAt = -Infinity;
function vimKey(e) {
  if (e.key !== 'g') { gAt = -Infinity; return {G: 'End', y: 'c'}[e.key] || e.key; }
  if (e.timeStamp - gAt < 800) { gAt = -Infinity; return 'Home'; }
  gAt = e.timeStamp;
  return '';
}

// Mouse users never see a selection outline on the agent grid.
const MOTION_KEYS = new Set(['Home', 'End', 'g', 'G', '{', '}', '0', '$']);
addEventListener('mousedown', () => document.body.classList.remove('keys'), true);
document.addEventListener('keydown', e => {
  if (e.key.startsWith('Arrow') || MOTION_KEYS.has(e.key)) document.body.classList.add('keys');
  if (asking) {
    if (e.key === 'Enter') { e.preventDefault(); answer(true); }
    else if (e.key === 'Escape') { e.preventDefault(); answer(false); }
    else if (e.key === 'Tab') e.preventDefault();
    return;
  }
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  if (isTyping(e.target)) {
    const f = BARS.find(b => b.input === e.target);
    if (f) {
      if (e.key === 'Escape') { e.preventDefault(); if (f.input.value) { f.input.value = ''; onSearch(f); } else f.input.blur(); }
      else if (e.key === 'Enter' || e.key === 'ArrowDown') { e.preventDefault(); f.input.blur(); }
    }
    return;
  }
  // A focused control keeps Enter and Space, and a <select> its arrows.
  const ctl = e.target.closest && e.target.closest('button,select,a,[role=button]');
  if (ctl && (e.key === 'Enter' || e.key === ' ' || (ctl.tagName === 'SELECT' && e.key.startsWith('Arrow')))) return;
  if (!E.help.hidden) { if (e.key === 'Escape' || e.key === '?') { e.preventDefault(); toggleHelp(false); } return; }
  if (e.key === '?') { e.preventDefault(); toggleHelp(true); return; }
  const key = vimKey(e);
  if (S.viewer) { viewerKeys(e, key); return; }
  if (e.key === 'Tab') { e.preventDefault(); setTab(TABS[(TABS.indexOf(S.tab) + (e.shiftKey ? TABS.length - 1 : 1)) % TABS.length]); return; }
  if (S.clearing && e.key === 'Escape') { e.preventDefault(); endClear(); return; }
  if (S.fClearing && e.key === 'Escape') { e.preventDefault(); endFClear(); return; }
  if (S.plClearing && e.key === 'Escape') { e.preventDefault(); endPlClear(); return; }
  if (S.tab === 'agent') agentKeys(e, key); else if (S.tab === 'feedback') feedbackKeys(e, key);
  else if (S.tab === 'whiteboard') whiteboardKeys(e, key); else if (S.tab === 'plans') plansKeys(e, key); else inboxKeys(e, key);
});

function agentKeys(e, key) {
  const it = byId.get(S.sel);
  switch (key) {
    case 'ArrowRight': moveAgent('right'); break;
    case 'ArrowLeft': moveAgent('left'); break;
    case 'ArrowDown': moveAgent('down'); break;
    case 'ArrowUp': moveAgent('up'); break;
    case 'Home': if (S.list[0]) { S.sel = S.list[0].id; markACard(true); } break;
    case 'End': { const all = E.sections.querySelectorAll('.acard'), l = all[all.length - 1]; if (l) { S.sel = l.dataset.id; markACard(true); } break; }
    case '{': sectionStep(-1); break;
    case '}': sectionStep(1); break;
    case '0': case '$': { const n = rowEdge(acards.get(S.sel), key === '$'); if (n) { S.sel = n.dataset.id; markACard(true); } break; }
    case 'Enter': case ' ': if (it) openViewer('agent', it.id); break;
    case 'c': copyPath(it); break;
    case 'Delete': case 'Backspace': deleteAgent(it); break;
    default: if (!filterKeys(FA, key)) return;
  }
  e.preventDefault();
}

function inboxKeys(e, key) {
  const it = inboxItem(S.inSel);
  switch (key) {
    case 'ArrowRight': moveInbox(1); break;
    case 'ArrowLeft': moveInbox(-1); break;
    case 'ArrowDown': moveInbox(gridCols(E.grid)); break;
    case 'ArrowUp': moveInbox(-gridCols(E.grid)); break;
    case 'Home': if (S.data.inbox[0]) { S.inSel = S.data.inbox[0].id; markCard(true); } break;
    case 'End': { const l = S.data.inbox[S.data.inbox.length - 1]; if (l) { S.inSel = l.id; markCard(true); } break; }
    case '0': case '$': { const n = rowEdge(cardNodes.get(S.inSel), key === '$'); if (n) { S.inSel = n.dataset.id; markCard(true); } break; }
    case 'Enter': case ' ': if (it && !it.pending) openViewer('inbox', it.id); break;
    case 'c': copyRef(it); break;
    case 'n': if (it) editNote(it); break;
    case 'Delete': case 'Backspace': deleteInbox(it); break;
    default: return;
  }
  e.preventDefault();
}

function feedbackKeys(e, key) {
  const it = fItem(S.fSel), items = S.fList;
  switch (key) {
    case 'ArrowRight': moveFeedback('right'); break;
    case 'ArrowLeft': moveFeedback('left'); break;
    case 'ArrowDown': moveFeedback('down'); break;
    case 'ArrowUp': moveFeedback('up'); break;
    case 'Home': if (items[0]) { S.fSel = items[0].id; markFCard(true); } break;
    case 'End': { const l = items[items.length - 1]; if (l) { S.fSel = l.id; markFCard(true); } break; }
    case '0': case '$': { const n = rowEdge(fNodes.get(S.fSel), key === '$'); if (n) { S.fSel = n.dataset.id; markFCard(true); } break; }
    case 'Enter': case ' ': if (it) openViewer('feedback', it.id); break;
    case 'c': copyFPrompt(it); break;
    case 'Delete': case 'Backspace': deleteFeedback(it); break;
    default: if (!filterKeys(FF, key)) return;
  }
  e.preventDefault();
}

function viewerKeys(e, key) {
  const agent = S.viewer.tab === 'agent', fb = S.viewer.tab === 'feedback', it = byId.get(S.viewer.id) || inboxItem(S.viewer.id);
  switch (key) {
    case 'ArrowRight': go(viewIndex() + 1, e.repeat); break;
    case 'ArrowLeft': go(viewIndex() - 1, e.repeat); break;
    case 'ArrowDown': if (agent) groupStep(1); else go(viewIndex() + 1, e.repeat); break;
    case 'ArrowUp': if (agent) groupStep(-1); else go(viewIndex() - 1, e.repeat); break;
    case '{': case '}': if (agent) groupStep(key === '}' ? 1 : -1); break;
    case 'Home': go(0, false); break;
    case 'End': go(viewList().length - 1, false); break;
    case 'Escape': if (S.expanded) setExpanded(false); else closeViewer(); break;
    case 'f': toggleFit(); break;
    case 'i': if (agent || fb) setExpanded(!S.expanded); break;
    case 'c': if (agent) copyPath(it); else if (fb) copyFPrompt(it); else copyRef(it); break;
    case 'Delete': case 'Backspace': if (agent) deleteAgent(it); else if (fb) deleteFeedback(it); else deleteInbox(it); break;
    case 'Tab': break;
    default: return;
  }
  e.preventDefault();
}

for (const b of E.tabs) b.addEventListener('click', () => setTab(b.dataset.tab));
for (const b of [...E.tabs, E.helpBtn, E.paste, E.vprev, E.vnext, E.vclose]) b.addEventListener('mousedown', e => e.preventDefault());

E.sections.addEventListener('click', e => {
  const pill = e.target.closest('.wpill');
  if (pill) { filterToWorktree(FA, pill.dataset.key); return; }
  const more = e.target.closest('.wmore');
  if (more) {
    const sec = more.closest('.wsec'), key = sec.dataset.key, g = S.groupOf.get(key);
    if (S.open.has(key)) {
      S.open.delete(key);
      // Collapsing hides the selection: move it to the section's newest.
      if (g && g.items.findIndex(i => i.id === S.sel) >= cols * 2) S.sel = g.items[0].id;
    } else S.open.add(key);
    renderSections();
    sec.scrollIntoView({block: 'nearest', behavior: reduceMotion.matches ? 'instant' : 'smooth'});
    return;
  }
  const n = e.target.closest('.acard'); if (!n) return;
  S.sel = n.dataset.id; markACard();
  openViewer('agent', n.dataset.id);
});
E.grid.addEventListener('mousedown', e => { if (e.target.closest('.chint')) e.preventDefault(); });
E.grid.addEventListener('click', e => {
  const n = e.target.closest('.card'); if (!n) return;
  const it = inboxItem(n.dataset.id); if (!it || it.pending) return;
  S.inSel = it.id; markCard();
  if (e.target.closest('.note-in')) return;
  if (e.target.closest('.cnote')) { editNote(it); return; }
  if (e.target.closest('.chint')) { copyRef(it); return; }
  openViewer('inbox', it.id);
});

E.fgrid.addEventListener('mousedown', e => { if (e.target.closest('.chint')) e.preventDefault(); });
E.fgrid.addEventListener('click', e => {
  const pill = e.target.closest('.wpill');
  if (pill) { filterToWorktree(FF, pill.dataset.key); return; }
  const n = e.target.closest('.fcard'); if (!n) return;
  const it = fItem(n.dataset.id); if (!it) return;
  S.fSel = it.id; markFCard();
  if (e.target.closest('.chint')) { copyFPrompt(it); return; }
  openViewer('feedback', it.id);
});
$('fclear').onclick = startFClear;
$('plclear').onclick = startPlClear;
E.wbgrid.addEventListener('click', e => { const pill = e.target.closest('.wpill'); if (pill) setProject(FW, pill.dataset.project); });
E.plgrid.addEventListener('click', e => { const pill = e.target.closest('.wpill'); if (pill) filterToWorktree(FP, pill.dataset.key); });

E.vprev.addEventListener('click', () => go(viewIndex() - 1, false));
E.vnext.addEventListener('click', () => go(viewIndex() + 1, false));
E.vclose.addEventListener('click', closeViewer);
E.vframe.addEventListener('click', toggleFit);
E.vstage.addEventListener('click', e => {
  if (S.expanded) { if (!E.descx.contains(e.target)) setExpanded(false); return; }
  if (e.target === E.vstage) closeViewer();
});
E.vcap.addEventListener('click', e => {
  const pill = e.target.closest('.wpill');
  if (pill) { const key = pill.dataset.key; closeViewer(); filterToWorktree(FA, key); return; }
  const a = e.target.closest('[data-act]'); if (!a) return;
  if (a.dataset.act === 'newest') go(0, false);
  else if (a.dataset.act === 'details' && a.classList.contains('more')) setExpanded(!S.expanded);
});

E.paste.addEventListener('click', e => { if (e.target.closest('#pick')) E.file.click(); else pasteFromClipboard(); });
E.paste.addEventListener('keydown', e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); pasteFromClipboard(); } });
addEventListener('focus', renderPasteBox);
addEventListener('blur', renderPasteBox);
E.file.addEventListener('change', () => { addFiles(E.file.files); E.file.value = ''; });
$('clear').onclick = startClear;
E.helpBtn.addEventListener('click', () => toggleHelp(E.help.hidden));
E.help.addEventListener('click', e => { if (e.target === E.help) toggleHelp(false); });

document.addEventListener('paste', e => {
  const files = [];
  for (const item of e.clipboardData ? e.clipboardData.items : []) {
    if (item.kind === 'file' && OK_TYPES.test(item.type)) { const f = item.getAsFile(); if (f) files.push(f); }
  }
  if (!files.length) return;
  e.preventDefault();
  addFiles(files);
});
let dragDepth = 0;
const hasFiles = e => e.dataTransfer && [...e.dataTransfer.types].includes('Files');
// Dropping on the inbox tab lights up the paste box instead of covering the page.
const dropTarget = () => S.tab === 'inbox' && !S.viewer ? E.paste : E.drop;
addEventListener('dragenter', e => {
  if (!hasFiles(e)) return; e.preventDefault();
  if (dragDepth++ === 0) { const t = dropTarget(); t.classList.add(t === E.paste ? 'over' : 'show'); if (t === E.paste) E.pasteTitle.textContent = 'Drop to add'; }
});
addEventListener('dragover', e => { if (!hasFiles(e)) return; e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; });
function endDrag() { dragDepth = 0; E.drop.classList.remove('show'); E.paste.classList.remove('over'); renderPasteBox(); }
addEventListener('dragleave', e => { if (!hasFiles(e)) return; if (--dragDepth <= 0) endDrag(); });
addEventListener('drop', e => { if (!hasFiles(e)) return; e.preventDefault(); endDrag(); addFiles(e.dataTransfer.files); });

function toggleHelp(show) {
  E.help.hidden = !show;
}
function helpRow(keys, what) { return `<div class="help-row"><span>${keys.map(kbd).join('')}</span><span>${esc(what)}</span></div>`; }
E.helpCard.innerHTML =
  `<div class="help-col"><h3>Agent Screenshots</h3>` +
  helpRow(['←', '↑', '↓', '→'], 'Move') +
  helpRow(['gg', 'G'], 'First / last') +
  helpRow(['0', '$'], 'Start / end of the row') +
  helpRow(['{', '}'], 'Previous / next worktree') +
  helpRow(['↵'], 'Zoom in (or click)') +
  helpRow(['esc'], 'Clear search, worktree, project') +
  helpRow(['/'], 'Search') +
  helpRow(['1', '–', '6'], '5m · 15m · 1h · 4h · Today · Any') +
  helpRow(['c', 'y'], 'Copy file path') +
  helpRow(['Del'], 'Delete') +
  `</div><div class="help-col"><h3>Zoom view</h3>` +
  helpRow(['←', '→'], 'Previous / next in the worktree') +
  helpRow(['↑', '↓', '{', '}'], 'Previous / next worktree') +
  helpRow(['Home', 'gg'], 'Newest in the worktree') +
  helpRow(['End', 'G'], 'Oldest in the worktree') +
  helpRow(['f'], 'Fit / actual size (or click)') +
  helpRow(['i'], 'Full description') +
  helpRow(['c', 'y'], 'Copy path or prompt') +
  helpRow(['esc'], 'Back to the grid') +
  `</div><div class="help-col"><h3>Screenshot Inbox</h3>` +
  helpRow([MOD, 'V'], 'Paste (or click the box)') +
  helpRow(['←', '↑', '↓', '→'], 'Move') +
  helpRow(['gg', 'G'], 'First / last') +
  helpRow(['0', '$'], 'Start / end of the row') +
  helpRow(['↵'], 'Open (or click)') +
  helpRow(['c', 'y'], 'Copy prompt') +
  helpRow(['n'], 'Edit note') +
  helpRow(['Del'], 'Delete') +
  `</div><div class="help-col"><h3>Plans</h3>` +
  helpRow(['←', '↑', '↓', '→'], 'Move') +
  helpRow(['↵'], 'Review the plan (or click)') +
  helpRow(['/'], 'Search') +
  helpRow(['1', '–', '6'], '5m · 15m · 1h · 4h · Today · Any') +
  helpRow(['esc'], 'Clear search, worktree, project') +
  `</div><div class="help-col"><h3>Feedback</h3>` +
  helpRow(['←', '↑', '↓', '→'], 'Move') +
  helpRow(['gg', 'G'], 'First / last') +
  helpRow(['0', '$'], 'Start / end of the row') +
  helpRow(['↵'], 'Open (or click)') +
  helpRow(['i'], 'Zoom view: every pin and reply') +
  helpRow(['c', 'y'], 'Copy prompt') +
  helpRow(['Del'], 'Delete') +
  helpRow(['/'], 'Search') +
  helpRow(['1', '–', '6'], '5m · 15m · 1h · 4h · Today · Any') +
  helpRow(['esc'], 'Clear search, worktree, project') +
  `</div><div class="help-col"><h3>Whiteboard</h3>` +
  helpRow(['←', '↑', '↓', '→'], 'Move') +
  helpRow(['↵'], 'Open the report in a new tab (or click)') +
  helpRow(['/'], 'Search') +
  helpRow(['1', '–', '6'], '5m · 15m · 1h · 4h · Today · Any') +
  helpRow(['esc'], 'Clear search, branch, project') +
  `</div><div class="help-foot"><span>${kbd('Tab')}&nbsp; Next tab</span><span>${kbd('?')}&nbsp; This help</span><span>${kbd('esc')}&nbsp; Close</span></div>`;

/* --------------------------------------------------------------- boot */

renderPasteBox();
if (BOOT.whiteboards) $('wb-dir').textContent = BOOT.whiteboards;
// The first render rewrites the hash, so read the link the page was opened with first.
const openedWith = location.hash;
apply(BOOT.items, false);
if (!fromHash(openedWith)) setTab(S.tab);
requestAnimationFrame(() => requestAnimationFrame(() => document.body.classList.remove('boot')));

setInterval(poll, 2500);
setInterval(tickTimes, 30000);
setInterval(renderLive, 1000);
renderLive();
document.addEventListener('visibilitychange', () => {
  if (document.hidden) return;
  for (const f of BARS) f.cutoff = computeCutoff(f);
  refreshAgent(); renderFeedback(); renderWhiteboard(); renderPlans(); tickTimes(); poll();
});
addEventListener('hashchange', () => fromHash());
</script>
</body>
</html>
"""

# The review page of one plan, served at /plan/P<n>. Self-contained like PAGE:
# no libraries, its own small markdown renderer (the text is escaped first).
PLAN_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Plan review · Screenshot Inbox</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect x='6' y='4' width='20' height='24' rx='4' fill='none' stroke='%2361afef' stroke-width='2.5'/%3E%3Cpath d='M11 12h10M11 17h10M11 22h6' stroke='%2361afef' stroke-width='2.5' stroke-linecap='round'/%3E%3C/svg%3E">
<style>
:root{
  color-scheme:dark;
  /* The whiteboard report's palette (skills/whiteboard/template.html), so a
     plan and the report of its branch look alike. Dark, then light. */
  --bg:#141413;--panel:#1c1c1a;--panel-2:#242422;--border:#2f2f2c;--border-strong:#3d3d39;
  --text:#e9e9e4;--dim:#cfcfc9;--muted:#a3a39c;--ghost:#75756f;
  --accent:#8ea2ff;--accent-soft:#232a45;--on-accent:#10132a;
  --add:#6fcf8e;--add-soft:#1b3324;--del:#ff8a7f;--del-soft:#3a1f1c;--mod:#f0b45a;--mod-soft:#3a2c16;
  --c0:#8ea2ff;--c1:#3bc9db;--c4:#b197fc;
  --shadow:0 10px 40px rgba(0,0,0,.5);--pill-l:77%;
  --hl-comment:rgba(142,162,255,.26);--hl-remove:rgba(255,138,127,.28);--hl-sel:rgba(142,162,255,.4);
  --font:system-ui,-apple-system,"Segoe UI",Inter,Roboto,sans-serif;
  --mono:ui-monospace,"JetBrains Mono","SF Mono",Menlo,Consolas,monospace;
  /* the names the text view was written with */
  --bg2:var(--panel);--raise:var(--panel);--raise2:var(--panel-2);--hi:var(--panel-2);
  --line:var(--border);--line2:var(--border);--line3:var(--border-strong);--faint:var(--muted);
  --mock:var(--mod);--mock-soft:var(--mod-soft);--live:var(--add);--live-soft:var(--add-soft);--on-live:var(--on-accent);
  --danger:var(--del);--danger-soft:var(--del-soft);--card:var(--panel);
}
@media (prefers-color-scheme:light){:root{
  color-scheme:light;
  --bg:#fbfbfa;--panel:#fff;--panel-2:#f3f3f1;--border:#e3e3df;--border-strong:#cfcfc9;
  --text:#1d1d1b;--dim:#3d3d39;--muted:#6b6b66;--ghost:#9a9a94;
  --accent:#3b5bdb;--accent-soft:#e8ecfd;--on-accent:#fff;
  --add:#1f7a3d;--add-soft:#e3f4e8;--del:#b42318;--del-soft:#fbe7e5;--mod:#a15c00;--mod-soft:#fcf0dc;
  --c0:#3b5bdb;--c1:#0c8599;--c4:#5f3dc4;
  --shadow:0 10px 40px rgba(0,0,0,.14);--pill-l:26%;
  --hl-comment:rgba(59,91,219,.18);--hl-remove:rgba(180,35,24,.16);--hl-sel:rgba(59,91,219,.28);
}}
*{box-sizing:border-box}
html,body{margin:0;height:100%;background:var(--bg);color:var(--text);font:13px/1.45 var(--font);-webkit-font-smoothing:antialiased}
body{display:grid;grid-template-rows:auto 1fr;overflow:hidden}
button{font:inherit;color:inherit;background:none;border:0;padding:0;margin:0;cursor:pointer}
button:disabled{cursor:default;opacity:.5}
:focus{outline:none}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
kbd{display:inline-block;min-width:19px;text-align:center;font:500 11px/1 var(--font);color:var(--faint);border:1px solid var(--line2);border-bottom-width:2px;border-radius:5px;padding:3px 5px 2px;background:var(--bg2)}
code{font:12.5px var(--mono);color:var(--dim);background:var(--raise);padding:1px 5px;border-radius:5px}
a{color:var(--accent)}
.bar{display:flex;align-items:center;gap:10px;height:50px;padding:0 14px 0 12px;background:var(--raise);border-bottom:1px solid var(--line);min-width:0}
.back{color:var(--dim);text-decoration:none;white-space:nowrap;padding:5px 8px;border-radius:7px}
.back:hover{background:var(--bg2);color:var(--text)}
.lbl{font:700 12px/1 var(--mono);color:var(--dim);background:var(--bg2);padding:5px 7px;border-radius:6px}
.ptitle{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0;flex:0 1 auto}
.seg{display:inline-flex;flex:none;gap:2px;padding:3px;border-radius:10px;background:var(--bg)}
.seg[hidden]{display:none}
.seg button{height:24px;padding:0 9px;border-radius:7px;color:var(--faint);font-size:12px;font-weight:500}
.seg button[aria-pressed=true]{background:var(--hi);color:var(--text);box-shadow:0 1px 2px rgba(0,0,0,.35)}
.srcb{flex:none;display:inline-flex;align-items:center;gap:7px;height:22px;padding:0 8px;border-radius:6px;background:var(--bg2);box-shadow:inset 0 0 0 1px var(--line2);font:12px var(--mono);color:var(--dim);max-width:280px;overflow:hidden;white-space:nowrap;text-overflow:ellipsis}
.srcb b{font:700 10.5px/1 var(--font);letter-spacing:.06em;text-transform:uppercase;color:var(--text)}
.srcb.pm b{color:var(--mock)}
.wpill{--h:220;flex:none;height:22px;line-height:22px;padding:0 10px;border-radius:11px;white-space:nowrap;background:hsl(var(--h) 38% 52% / .17);color:hsl(var(--h) 62% var(--pill-l));font-size:12px;font-weight:600;max-width:260px;overflow:hidden;text-overflow:ellipsis}
.state{display:flex;align-items:center;gap:8px;margin-left:auto;color:var(--dim);font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.state i{flex:none;width:7px;height:7px;border-radius:50%;background:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.state.ok i{background:var(--live);box-shadow:0 0 0 3px var(--live-soft)}
.state.no i{background:var(--mock);box-shadow:0 0 0 3px var(--mock-soft)}
.layout{display:grid;grid-template-columns:minmax(0,1fr) clamp(300px,27vw,380px);min-height:0}
body.noside .layout{grid-template-columns:minmax(0,1fr)}body.noside .side{display:none}
.sidet{flex:none;height:26px;padding:0 10px;border-radius:7px;box-shadow:inset 0 0 0 1px var(--line2);color:var(--dim);font-size:12.5px;font-weight:500;white-space:nowrap}
.sidet:hover{color:var(--text)}.sidet[aria-pressed=true]{background:var(--hi);color:var(--text)}
.sidet b{margin-left:5px;color:var(--accent);font-weight:600}
.docw{overflow:auto;padding:22px 40px 120px;position:relative}
.dbar{max-width:740px;margin:0 auto 10px;display:flex;align-items:center;gap:10px;color:var(--faint);font-size:12.5px;min-height:28px}
.dbar .sp{flex:1}
.dbadge{font:600 12px/1 var(--mono);padding:6px 8px;border-radius:7px;background:var(--bg2);box-shadow:inset 0 0 0 1px var(--line2);color:var(--dim)}
.dbadge[aria-pressed=true]{box-shadow:inset 0 0 0 1.5px var(--accent);color:var(--text)}
.dbadge b{color:var(--live);font-weight:600}.dbadge s{color:var(--danger);text-decoration:none}
.md{max-width:740px;margin:0 auto;font-size:14.5px;line-height:1.65}
.md h1{font-size:24px;line-height:1.25;margin:4px 0 14px;letter-spacing:-.01em}
.md h2{font-size:16px;margin:24px 0 6px}
.md h3,.md h4,.md h5,.md h6{font-size:14.5px;margin:18px 0 4px}
.md p{margin:8px 0;color:var(--dim)}
.md ul,.md ol{margin:6px 0;padding-left:24px;color:var(--dim)}
.md li{margin:4px 0}
.md li::marker{color:var(--faint)}
.md blockquote{margin:10px 0;padding:2px 0 2px 14px;border-left:3px solid var(--line3);color:var(--faint)}
.md pre{background:var(--raise);border-radius:8px;padding:12px 14px;overflow:auto;font:12.5px/1.55 var(--mono)}
.md pre code{background:none;padding:0}
.md hr{border:0;border-top:1px solid var(--line2);margin:18px 0}
.md table{border-collapse:collapse;margin:10px 0;font-size:13.5px;display:block;overflow-x:auto}
.md th,.md td{border:1px solid var(--line2);padding:5px 9px;text-align:left;vertical-align:top}
.md th{background:var(--raise)}
.md strong{color:var(--text)}
.md .cb{color:var(--faint);margin-right:4px}
.md.editable{cursor:text}
::highlight(pn-comment){background-color:var(--hl-comment)}
::highlight(pn-remove){background-color:var(--hl-remove);text-decoration:line-through;text-decoration-color:var(--danger)}
::highlight(pn-sel){background-color:var(--hl-sel)}
.qans{display:flex;gap:8px;align-items:center;margin:6px 0 10px}
.qans input{flex:1;min-width:0;height:30px;border-radius:7px;border:1px solid var(--line2);background:var(--bg2);color:var(--text);font:13px var(--font);padding:0 9px}
.qans input:focus{border-color:var(--accent)}
.qans .qn{font:700 10.5px/1 var(--font);letter-spacing:.06em;text-transform:uppercase;color:var(--mock)}
.qans.ro{color:var(--text);font-size:13px}
.diff{max-width:900px;margin:0 auto;font:13px/1.6 var(--mono);border:1px solid var(--line2);border-radius:10px;overflow:hidden;background:var(--bg2)}
.dl{display:grid;grid-template-columns:22px 1fr;white-space:pre-wrap;overflow-wrap:anywhere;padding:0 12px 0 0}
.dl::before{content:" ";text-align:center;color:var(--faint)}
.dl.add{background:var(--live-soft)}.dl.add::before{content:"+";color:var(--live)}
.dl.del{background:var(--danger-soft);color:var(--dim)}.dl.del::before{content:"−";color:var(--danger)}
.dl.mod{background:color-mix(in srgb,var(--mock-soft) 60%,transparent)}.dl.mod::before{content:"~";color:var(--mock)}
.dl ins{background:var(--live-soft);color:var(--text);text-decoration:none;box-shadow:inset 0 -2px 0 var(--live)}
.dl del{color:var(--danger);text-decoration-color:var(--danger)}
.dgap{padding:2px 12px 2px 22px;color:var(--faint);background:var(--raise);font:12px var(--font)}
.side{border-left:1px solid var(--line2);background:var(--raise);display:grid;grid-template-rows:minmax(0,1fr) auto;min-height:0}
.notes{overflow:auto;padding:12px;display:grid;gap:9px;align-content:start}
.notes h3{margin:4px 4px 0;font-size:13px;display:flex;gap:8px;align-items:baseline}
.notes h3 span{color:var(--faint);font-weight:500}
.hint{color:var(--faint);font-size:12.5px;margin:0 4px;line-height:1.5}
.sum{display:flex;gap:10px;margin:0 4px;font-size:12px}
.sum .ok{color:var(--live)}.sum .chk{color:var(--mock)}
.note{background:var(--bg2);border-radius:10px;box-shadow:inset 0 0 0 1px var(--line2);padding:9px 11px;cursor:pointer}
.note:hover{box-shadow:inset 0 0 0 1px var(--line3)}
.note .h{display:flex;gap:8px;align-items:center;font-size:11.5px;color:var(--faint);font-weight:600;text-transform:uppercase;letter-spacing:.05em}
.note .h .x{margin-left:auto;color:var(--faint);font-size:15px;line-height:1;padding:0 3px;border-radius:5px;text-transform:none}
.note .h .x:hover{color:var(--danger);background:var(--danger-soft)}
.n{display:inline-grid;place-items:center;min-width:18px;height:18px;border-radius:9px;background:var(--accent);color:var(--on-accent);font:700 10.5px/1 var(--font);padding:0 4px}
.n.remove{background:var(--danger);color:#fff}.n.answer{background:var(--mock);color:var(--on-live)}.n.general{background:var(--line3);color:var(--text)}
.k.comment{color:var(--accent)}.k.remove{color:var(--danger)}.k.answer{color:var(--mock)}
.note .q{margin:6px 0 3px;color:var(--faint);font-size:12px;border-left:2px solid var(--line3);padding-left:8px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.note .t{font-size:13px;white-space:pre-wrap;overflow-wrap:anywhere}
.note .res{margin-top:6px;font-size:12px;font-weight:600}
.res.ok{color:var(--live)}.res.chk{color:var(--mock)}.res.na{color:var(--faint);font-weight:500}
.decide{border-top:1px solid var(--line2);padding:12px;display:grid;gap:9px}
.decide textarea{width:100%;height:58px;resize:vertical;border-radius:8px;border:1px solid var(--line2);background:var(--bg);color:var(--text);font:13px/1.45 var(--font);padding:7px 9px}
.decide textarea:focus{border-color:var(--accent)}
.row{display:flex;gap:8px}
.btn{height:34px;padding:0 12px;border-radius:8px;display:inline-flex;align-items:center;justify-content:center;gap:7px;white-space:nowrap;font-weight:600;flex:1}
.btn.line{box-shadow:inset 0 0 0 1px var(--line2);color:var(--dim);font-weight:500}
.btn.line:hover{background:var(--bg2);color:var(--text)}
.btn.good{background:var(--live);color:var(--on-live)}
.btn.warn{background:var(--danger);color:#fff}
.dhint{color:var(--faint);font-size:12px;text-align:center}
.gate{display:flex;gap:10px;align-items:flex-start;padding:9px 10px;border-radius:9px;background:var(--danger-soft);font-size:12px;color:var(--dim);line-height:1.4;text-align:left;width:100%}
.gate b{color:var(--text);font-size:12.5px}
.sw{flex:none;width:30px;height:18px;border-radius:9px;background:var(--line3);position:relative;margin-top:2px;transition:background-color .12s}
.sw i{position:absolute;top:2px;left:2px;width:14px;height:14px;border-radius:50%;background:#fff;transition:left .12s}
.gate.on .sw{background:var(--danger)}.gate.on .sw i{left:14px}
.gate:not(.on){background:var(--bg2);box-shadow:inset 0 0 0 1px var(--line2)}
.done{padding:10px 12px;border-radius:9px;font-size:13px;line-height:1.5}
.done.ok{background:var(--live-soft)}.done.no{background:var(--mock-soft)}
.done b{display:block}
.pop{position:absolute;z-index:5;width:400px;background:var(--panel);border:1px solid var(--line2);border-radius:11px;box-shadow:var(--shadow);padding:8px}
.pop[hidden]{display:none}
.pop .tools{display:flex;gap:4px;padding-bottom:8px;border-bottom:1px solid var(--line2);margin-bottom:8px}
.pop .tools button{height:26px;padding:0 9px;border-radius:7px;color:var(--dim);display:inline-flex;gap:6px;align-items:center}
.pop .tools button[aria-pressed=true]{background:var(--accent-soft);color:var(--accent);font-weight:600}
.pop .tools button.rm[aria-pressed=true]{background:var(--danger-soft);color:var(--danger)}
.pop textarea{width:100%;height:60px;resize:none;border-radius:8px;border:1px solid var(--accent);background:var(--bg);color:var(--text);font:13px/1.45 var(--font);padding:7px 9px}
.pop .prow{display:flex;align-items:center;gap:8px;margin-top:6px;color:var(--faint);font-size:12px}
.pop .prow span{flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.toast{position:fixed;z-index:40;left:50%;bottom:26px;display:flex;align-items:center;gap:12px;max-width:min(680px,calc(100vw - 32px));padding:9px 12px 9px 15px;border-radius:11px;background:var(--panel);border:1px solid var(--line2);box-shadow:var(--shadow);font-size:13px;opacity:0;transform:translate(-50%,8px);visibility:hidden;transition:opacity .14s,transform .14s,visibility 0s .14s}
.toast.show{opacity:1;transform:translate(-50%,0);visibility:visible;transition:opacity .14s,transform .14s,visibility 0s}
/* ---------- the picture: drawn from the plan's ```whiteboard block */
body[data-view=glance] [data-tier=deep]{display:none!important}
.vis{max-width:1080px;margin:0 auto;font-size:14px;line-height:1.5}
.vis[hidden],.md[hidden]{display:none}
.pcard{background:var(--panel);border:1px solid var(--border);border-radius:12px}
.pwarn{max-width:1080px;margin:0 auto 12px;padding:8px 12px;border-left:3px solid var(--mod);background:var(--mod-soft);border-radius:0 8px 8px 0;font-size:13px;color:var(--dim)}
.pwarn summary{cursor:pointer;color:var(--text)}.pwarn ul{margin:6px 0 2px;padding-left:20px}
.md+.pwarn,.pwarn.txt{max-width:740px}
.strip{display:grid;grid-template-columns:auto minmax(0,1fr);gap:6px 16px;align-items:baseline;padding:12px 16px;margin:0 0 12px;border-left:4px solid var(--accent)}
.strip .call{font-weight:700;font-size:12px;text-transform:uppercase;letter-spacing:.07em;color:var(--accent);white-space:nowrap}
.strip .goal{margin:0;font-size:16px;line-height:1.45;color:var(--text)}
.strip .tally{grid-column:2;display:flex;gap:6px;flex-wrap:wrap;align-items:center;font-size:12.5px;color:var(--muted)}
.tally .qn{color:var(--c4);font-weight:600}.tally .sep{width:1px;height:15px;background:var(--border-strong);margin:0 5px}
.revs{display:flex;gap:6px 8px;align-items:center;flex-wrap:wrap;margin:-4px 0 12px;padding:7px 12px;border:1px dashed var(--accent);border-radius:10px;background:color-mix(in srgb,var(--accent-soft) 45%,transparent);font-size:12.5px}
.revs>b{color:var(--accent);font-size:11.5px;text-transform:uppercase;letter-spacing:.06em;margin-right:2px}
.rchip{display:inline-flex;align-items:center;gap:5px;padding:1px 8px;border-radius:999px;background:var(--panel);border:1px solid var(--border);white-space:nowrap;color:var(--dim)}
.rchip .a{color:var(--add);font-weight:700}.rchip .d{color:var(--del);font-weight:700}.rchip .c{color:var(--mod);font-weight:700}
button.rchip{cursor:pointer;color:var(--accent);border-color:var(--accent)}
.rchip.ok{color:var(--add);border-color:var(--add);margin-left:auto}.rchip.chk{color:var(--mod);border-color:var(--mod)}
.arch{display:grid;grid-template-columns:minmax(0,.8fr) minmax(0,1.45fr);gap:12px}
.arch.one{grid-template-columns:minmax(0,1fr)}
.dg{overflow:hidden;display:flex;flex-direction:column;min-width:0}
.dg>header{display:flex;align-items:center;gap:8px;padding:8px 12px;border-bottom:1px solid var(--border);font-size:13.5px;font-weight:600}
.dg>header .tag{font-weight:500;color:var(--ghost);font-size:12px}.dg>header .hint{font-weight:400;color:var(--ghost);font-size:12px;margin-left:auto}
.dg .canvas{flex:1;padding:12px;display:flex;justify-content:center;align-items:center;overflow-x:auto;min-height:80px}
.dg .canvas svg{max-width:100%;height:auto;max-height:min(70vh,640px)}
body[data-view=glance] .arch .canvas svg{max-height:360px}
.dg .canvas.wide{justify-content:flex-start;align-items:flex-start;overflow:auto}
.dg .canvas.wide svg{flex:none}
.dg>header .enl{margin-left:8px;height:24px;padding:0 9px;border-radius:7px;box-shadow:inset 0 0 0 1px var(--border-strong);font-size:12px;font-weight:500;color:var(--muted)}
.dg>header .enl:hover{color:var(--text)}
.dg>header .hint+.enl{margin-left:12px}
#enlarge{position:fixed;inset:0;z-index:60;background:var(--bg);overflow:auto;padding:52px 24px 24px;display:flex;justify-content:center;align-items:flex-start}
#enlarge[hidden]{display:none}
#enlarge svg{max-width:none!important;max-height:none!important;width:auto!important;height:auto!important}
#enlarge>header{position:fixed;top:0;left:0;right:0;display:flex;align-items:center;gap:10px;padding:10px 16px;background:var(--panel);border-bottom:1px solid var(--border);font-weight:600;z-index:1}
#enlarge>header span{flex:1}#enlarge>header button{height:28px;padding:0 12px;border-radius:7px;box-shadow:inset 0 0 0 1px var(--border-strong)}
.step .dg .canvas svg{max-height:460px}
.dg .canvas .err{color:var(--del);background:var(--del-soft);padding:10px;border-radius:8px;font-size:12.5px;white-space:pre-wrap;width:100%}
.dg .canvas .wait{color:var(--ghost);font-size:12.5px}
.legend{display:flex;gap:5px 14px;flex-wrap:wrap;font-size:12px;color:var(--muted);padding:0 14px 8px}
.lsw{display:inline-block;width:11px;height:11px;border-radius:3px;margin-right:6px;vertical-align:-1px;background:var(--fc);border:1px solid var(--border-strong)}
.lsw.st-added{background:var(--add-soft);border:1.5px solid var(--add)}.lsw.st-changed{background:var(--mod-soft);border:1.5px solid var(--mod)}.lsw.st-removed{background:var(--del-soft);border:1.5px dashed var(--del)}
.legend .rv i{display:inline-block;font:700 9.5px/14px var(--font);padding:0 5px;border-radius:4px;background:var(--accent);color:var(--on-accent);margin-right:5px}.legend .rv i.gone{background:var(--del)}
.dg g.node.added>:is(rect,polygon,path,circle,ellipse){fill:var(--add-soft)!important;stroke:var(--add)!important;stroke-width:2px!important}
.dg g.node.changed>:is(rect,polygon,path,circle,ellipse){fill:var(--mod-soft)!important;stroke:var(--mod)!important;stroke-width:2px!important}
.dg g.node.removed>:is(rect,polygon,path,circle,ellipse){fill:var(--del-soft)!important;stroke:var(--del)!important;stroke-dasharray:5 3}
.dg g.node.removed .nodeLabel{text-decoration:line-through;opacity:.8}
.dg g.node.gone>:is(rect,polygon,path,circle){fill:transparent!important;stroke:var(--del)!important;stroke-dasharray:4 3}
.dg g.node.gone .nodeLabel{text-decoration:line-through;opacity:.6}
.dg g.node.revnew>:is(rect,polygon,path,circle){stroke:var(--accent)!important;stroke-width:2.5px!important}
.dg .pl-node{cursor:pointer}.dg .pl-node:hover{filter:drop-shadow(0 0 4px var(--accent))}
.dg .pl-node.sel>:is(rect,polygon,path,circle){stroke:var(--accent)!important;stroke-width:3.5px!important}
.dg .pl-node.sel{filter:drop-shadow(0 0 6px var(--accent))}
.dg .caption{padding:10px 16px 4px;font-size:14.5px;border-top:1px solid var(--border);color:var(--dim)}
.pc-high{--pc:var(--del)}.pc-medium{--pc:var(--mod)}.pc-low{--pc:var(--add)}.pc-question{--pc:var(--c4)}.pc-decision{--pc:var(--accent)}
.pinmark{cursor:pointer}.pinmark :is(circle,rect){fill:var(--pc)!important;stroke:var(--panel)!important;stroke-width:2.5px!important}
.pinmark text{fill:var(--on-accent)!important;font:700 12px var(--font)!important}
.notemark circle{fill:var(--panel)!important;stroke:var(--accent)!important;stroke-width:1.6px!important}
.notemark text{fill:var(--accent)!important;font:700 10px var(--font)!important}
.revmark rect{fill:var(--accent)!important;stroke:var(--panel)!important;stroke-width:1.5px!important}
.revmark text{fill:var(--on-accent)!important;font-weight:700!important;font-family:var(--font)!important}.revmark.gone rect{fill:var(--del)!important}
.pn{display:inline-grid;place-items:center;min-width:21px;height:21px;padding:0 5px;border-radius:999px;background:var(--pc);color:var(--on-accent);font-size:11.5px;font-weight:700;cursor:pointer;font-variant-numeric:tabular-nums;flex:none}
.pn.sq{border-radius:5px}
.plist{list-style:none;margin:0;padding:4px 10px 10px;display:grid;gap:2px}
.plist li{display:grid;grid-template-columns:28px minmax(0,1fr);gap:8px;align-items:baseline;padding:5px 8px;border-radius:7px;font-size:13.5px;cursor:pointer}
.plist li:hover{background:var(--panel-2)}
.plist .k,.pcards .k{font-size:11px;color:var(--pc);text-transform:uppercase;letter-spacing:.05em;font-weight:700;margin-left:8px;white-space:nowrap}
.plist .t{color:var(--muted)}.mine{color:var(--accent);font-size:12px;font-weight:600;margin-left:6px}
.rtag{display:inline-block;margin-left:6px;font-size:11px;padding:0 7px;border-radius:999px;border:1px solid var(--accent);color:var(--accent)}
.pcards{display:grid;grid-template-columns:repeat(auto-fit,minmax(205px,1fr));gap:12px;margin:12px 0}
.qc{padding:10px 14px 12px;border-left:3px solid var(--pc)}
.qc .qh{display:flex;gap:8px;align-items:baseline;cursor:pointer}.qc .qh b{font-size:14px;line-height:1.4}
.qc .on{font-size:12px;color:var(--ghost);margin:2px 0 6px 31px}
.qc .on code{font:12px var(--font);background:var(--panel-2);padding:0 5px;border-radius:4px;color:var(--muted)}
.qc .body{margin-left:31px;font-size:13.5px;color:var(--muted)}
.opts{display:grid;gap:5px;margin:2px 0 0 31px}
.opt{display:grid;grid-template-columns:16px minmax(0,1fr);gap:9px;align-items:start;text-align:left;padding:6px 10px 7px;border-radius:9px;border:1px solid var(--border-strong);background:var(--panel);color:var(--text)}
.opt:not(:disabled):hover{background:var(--panel-2)}.opt:disabled{cursor:default}
.opt .r{width:14px;height:14px;margin-top:3px;border-radius:50%;border:1.5px solid var(--ghost)}
.opt .l{display:block;font-size:13px;font-weight:600;line-height:1.35}
.opt .d{display:block;font-size:12px;color:var(--muted);line-height:1.4;margin-top:2px}
.opt.rec{border-color:color-mix(in srgb,var(--c4) 55%,transparent)}
.opt .rec-tag{display:inline-block;margin-left:6px;padding:0 7px;border-radius:999px;font-size:10.5px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;vertical-align:1px;background:color-mix(in srgb,var(--c4) 20%,transparent);color:var(--c4)}
.opt[aria-pressed=true]{background:color-mix(in srgb,var(--c4) 14%,var(--panel));border-color:var(--c4)}
.opt[aria-pressed=true] .r{border-color:var(--c4);background:radial-gradient(circle,var(--c4) 0 3.5px,transparent 4px)}
.qc input{margin:8px 0 0 31px;width:calc(100% - 31px);height:30px;font:13px var(--font);padding:0 9px;border:1px solid var(--border-strong);border-radius:7px;background:var(--bg);color:var(--text)}
.qc input:focus{border-color:var(--c4)}
.qc .ans{margin:8px 0 0 31px;font-size:13px;color:var(--text)}.qc .ans span{color:var(--ghost)}
.qc.done{--pc:var(--accent)}
.fmap{display:flex;flex-wrap:wrap;gap:3px;margin:8px 12px 10px;height:120px;align-content:stretch}
body[data-view=glance] .fmap{height:44px;flex-wrap:nowrap}
.fmap .tf{position:relative;flex:var(--w) 1 0;min-width:64px;background:var(--fc);border:1px solid var(--panel);border-radius:4px;padding:2px 6px;overflow:hidden;font-size:11px;line-height:1.3;cursor:pointer}
.fmap .tf span{display:block;font-family:var(--mono);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:var(--text)}
.fmap .tf small{color:var(--muted)}.fmap .tf.new{outline:2px solid var(--add);outline-offset:-2px}.fmap .tf em{font-style:normal;font-weight:700;color:var(--add);font-size:10px;text-transform:uppercase}
.r-logic{--fc:color-mix(in srgb,var(--c0) 30%,var(--panel))}.r-tests{--fc:color-mix(in srgb,var(--c1) 30%,var(--panel))}.r-docs{--fc:color-mix(in srgb,var(--c4) 22%,var(--panel))}
.fh{display:flex;align-items:center;gap:10px;padding:8px 12px;border-bottom:1px solid var(--border);font-size:13px;flex-wrap:wrap}
.fh .hint{color:var(--ghost);font-size:12px}.fh .legend{padding:0;margin-left:auto}
.next{display:flex;gap:12px;align-items:center;justify-content:space-between;margin:10px 0 0;padding:6px 8px 6px 14px;border:1px dashed var(--border-strong);border-radius:12px;color:var(--muted);font-size:13.5px}
.next button,.vbtn{height:28px;padding:0 12px;border-radius:7px;background:var(--accent);color:var(--on-accent);font-weight:600}
.steps h4{font-size:12px;text-transform:uppercase;letter-spacing:.07em;color:var(--muted);margin:26px 0 8px}
.step{margin:0 0 34px}
.step .eye{font-size:12px;text-transform:uppercase;letter-spacing:.07em;color:var(--muted);display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.step .eye a{text-transform:none;letter-spacing:0;color:var(--muted);cursor:pointer}
.step h3{font-size:20px;line-height:1.3;margin:4px 0 10px;letter-spacing:-.01em}
.rb{font-size:11.5px;padding:0 8px;border-radius:999px;border:1px solid var(--pc);color:var(--pc);text-transform:none;letter-spacing:0}
.stext{padding:4px 18px 8px}.stext.md{max-width:none;font-size:14px}
.touch{list-style:none;margin:10px 0 0;padding:0;display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.touch .lead{font-size:12.5px;color:var(--ghost)}
.touch button{display:inline-flex;gap:6px;align-items:center;font:12px var(--mono);padding:2px 8px;border-radius:6px;background:var(--panel-2);color:var(--muted)}
.touch button.added{background:var(--add-soft);color:var(--add)}.touch button.changed{background:var(--mod-soft);color:var(--mod)}.touch button.removed{background:var(--del-soft);color:var(--del)}
.touch small{font:700 10px var(--font);text-transform:uppercase;letter-spacing:.05em;opacity:.85}
.pinfo h5{margin:0 26px 4px 0;font-size:14px;display:flex;gap:8px;align-items:center}
.pinfo .st{font-size:11px;font-weight:600;padding:0 7px;border-radius:999px;border:1px solid currentColor}
.pinfo .st.added{color:var(--add)}.pinfo .st.changed{color:var(--mod)}.pinfo .st.removed{color:var(--del)}
.pinfo p{margin:0 0 6px;color:var(--muted);font-size:13px}
.pinfo .plist{padding:0 0 6px}.pinfo .plist li{cursor:default;font-size:13px;padding:3px 2px}
.pinfo .refs{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 8px}
.pinfo+.tools{border-top:1px solid var(--line2);padding-top:8px}
.pop.ro .tools,.pop.ro textarea,.pop.ro .prow{display:none}
.note .where{font-size:12px;color:var(--faint);margin:5px 0 2px}.note .where b{color:var(--text);font-weight:600}
@media (max-width:1100px){.srcb{display:none}}
@media (max-width:900px){.layout{grid-template-columns:1fr;grid-template-rows:auto auto;overflow:auto}.side{border-left:0;border-top:1px solid var(--line2)}.docw{overflow:visible;padding:18px 16px 40px}.srcb,.wpill{display:none}}
</style>
</head>
<body>
<header class="bar">
  <a class="back" href="/#p">← Plans</a>
  <span class="lbl" id="lbl"></span><span class="ptitle" id="ptitle"></span>
  <div class="seg" id="tabs" hidden></div>
  <div class="seg" id="vers"></div>
  <span class="srcb" id="srcb"></span>
  <span class="wpill" id="wpill"></span>
  <span class="state" id="state"><i></i><span id="state-t"></span></span>
  <button class="sidet" id="sidet" title="Show or hide the notes panel (n)"></button>
</header>
<main class="layout">
  <div class="docw" id="docw">
    <div class="dbar" id="dbar"></div>
    <div id="twarn"></div>
    <div id="vis" class="vis" hidden></div>
    <article class="md" id="doc"></article>
    <div class="pop" id="pop" hidden>
      <div class="pinfo" id="pinfo"></div>
      <div class="tools"><button id="pk-comment" aria-pressed="true">✎ Comment</button><button class="rm" id="pk-remove" aria-pressed="false">⌫ Remove</button></div>
      <textarea id="ptext" placeholder="What should change?" aria-label="Your note"></textarea>
      <div class="prow"><span id="pquote"></span><button class="btn line" id="pcancel" style="flex:none;height:26px">Cancel <kbd>esc</kbd></button><button class="btn good" id="psave" style="flex:none;height:26px;background:var(--accent);color:var(--on-accent)">Save <kbd>↵</kbd></button></div>
    </div>
  </div>
  <aside class="side">
    <div class="notes" id="notes"></div>
    <div class="decide" id="decide"></div>
  </aside>
</main>
<div class="toast" id="toast" role="status"></div>
<script>window.__PLAN__ = null/*__PLAN__*/;</script>
<script>
'use strict';
const BOOT = window.__PLAN__ || {plan: null};
const $ = id => document.getElementById(id);
const W = {'X-Screenshot-Inbox': '1', 'Content-Type': 'application/json'};
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
const norm = s => String(s || '').replace(/\s+/g, ' ').trim().toLowerCase();
const hm = iso => { const d = new Date(iso); return isNaN(d) ? '' : d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}); };
const store = {
  get(k, d) { try { const v = localStorage.getItem('si.plan.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { if (v === null) localStorage.removeItem('si.plan.' + k); else localStorage.setItem('si.plan.' + k, JSON.stringify(v)); } catch {} },
};
function hue(key) {
  let h = 2166136261;
  for (let i = 0; i < key.length; i++) h = Math.imul(h ^ key.charCodeAt(i), 16777619);
  return (110 + (h >>> 0) % 280) % 360;
}
let toastTimer = 0;
function toast(html, ms = 2600) {
  $('toast').innerHTML = html; $('toast').classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').classList.remove('show'), ms);
}
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch {}
  const ta = document.createElement('textarea'); ta.value = text; ta.style.cssText = 'position:fixed;opacity:0';
  document.body.append(ta); ta.select(); let ok = false; try { ok = document.execCommand('copy'); } catch {} ta.remove(); return ok;
}

/* ------------------------------------------------------------ markdown */

// Enough markdown for plans: headings, paragraphs, lists (nested by
// indent), task boxes, fenced code, quotes, rules, pipe tables, and inline
// code, bold, italic, strike and http(s) links. Everything is escaped first.
function inline(t) {
  return t.split(/(`[^`]+`)/).map((part, i) => {
    if (i % 2) return '<code>' + esc(part.slice(1, -1)) + '</code>';
    return esc(part)
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (m, txt, url) => `<a href="${url}" target="_blank" rel="noopener noreferrer">${txt}</a>`)
      .replace(/\*\*(?=\S)(.+?\S)\*\*/g, '<strong>$1</strong>')
      .replace(/~~(?=\S)(.+?\S)~~/g, '<del>$1</del>')
      .replace(/(^|[^\w*])\*(?=\S)([^*]+?\S)\*(?!\w)/g, '$1<em>$2</em>')
      .replace(/(^|[^\w])_(?=\S)([^_]+?\S)_(?!\w)/g, '$1<em>$2</em>');
  }).join('');
}
const LIST = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/;
const BLOCK = /^\s{0,3}(#{1,6}\s|```|>|(\s*[-*_]){3,}\s*$|\|)/;
function md(src) {
  const lines = src.replace(/\r\n?/g, '\n').split('\n'), out = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    let m;
    if ((m = line.match(/^\s{0,3}```(.*)$/))) {
      const body = []; i++;
      while (i < lines.length && !/^\s{0,3}```\s*$/.test(lines[i])) body.push(lines[i++]);
      i++; out.push('<pre><code>' + esc(body.join('\n')) + '</code></pre>'); continue;
    }
    if ((m = line.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/))) { out.push(`<h${m[1].length}>${inline(m[2])}</h${m[1].length}>`); i++; continue; }
    if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) { out.push('<hr>'); i++; continue; }
    if (/^\s{0,3}>/.test(line)) {
      const body = [];
      while (i < lines.length && /^\s{0,3}>/.test(lines[i])) body.push(lines[i++].replace(/^\s{0,3}>\s?/, ''));
      out.push('<blockquote>' + md(body.join('\n')) + '</blockquote>'); continue;
    }
    if (/^\s*\|/.test(line) && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
      const cells = l => l.trim().replace(/^\||\|$/g, '').split('|').map(c => inline(c.trim()));
      const head = cells(line); i += 2; const rows = [];
      while (i < lines.length && /^\s*\|/.test(lines[i])) rows.push(cells(lines[i++]));
      out.push('<table><thead><tr>' + head.map(c => `<th>${c}</th>`).join('') + '</tr></thead><tbody>'
        + rows.map(r => '<tr>' + r.map(c => `<td>${c}</td>`).join('') + '</tr>').join('') + '</tbody></table>');
      continue;
    }
    if (LIST.test(line)) { const r = list(lines, i); out.push(r.html); i = r.end; continue; }
    const para = [];
    while (i < lines.length && lines[i].trim() && !BLOCK.test(lines[i]) && !LIST.test(lines[i])) para.push(lines[i++].trim());
    out.push('<p>' + inline(para.join(' ')) + '</p>');
  }
  return out.join('\n');
}
function list(lines, start) {
  const first = lines[start].match(LIST), indent = first[1].length, ordered = /\d/.test(first[2]);
  const items = []; let i = start;
  while (i < lines.length) {
    const m = lines[i].match(LIST);
    if (m && m[1].length === indent) { items.push({text: [m[3]], sub: []}); i++; continue; }
    if (m && m[1].length > indent && items.length) { const r = list(lines, i); items[items.length - 1].sub.push(r.html); i = r.end; continue; }
    if (lines[i].trim() && !m && /^\s+/.test(lines[i]) && items.length && !BLOCK.test(lines[i].trim())) { items[items.length - 1].text.push(lines[i].trim()); i++; continue; }
    if (!lines[i].trim() && i + 1 < lines.length && (lines[i + 1].match(LIST) || [, ''])[1].length >= indent && LIST.test(lines[i + 1])) { i++; continue; }
    break;
  }
  const li = it => {
    let t = it.text.join(' '), box = '';
    const cb = t.match(/^\[([ xX])\]\s+(.*)$/);
    if (cb) { box = `<span class="cb">${cb[1] === ' ' ? '☐' : '☑'}</span>`; t = cb[2]; }
    return `<li>${box}${inline(t)}${it.sub.join('')}</li>`;
  };
  const tag = ordered ? 'ol' : 'ul';
  return {html: `<${tag}>` + items.map(li).join('') + `</${tag}>`, end: i};
}

/* ---------------------------------------------------------------- diff */

function lcsOps(a, b) {
  const n = a.length, m = b.length;
  if (n * m > 4e6) return [...a.map(x => ['-', x]), ...b.map(y => ['+', y])];
  const w = m + 1, t = new Uint32Array((n + 1) * w);
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--)
    t[i * w + j] = a[i] === b[j] ? t[(i + 1) * w + j + 1] + 1 : Math.max(t[(i + 1) * w + j], t[i * w + j + 1]);
  const ops = []; let i = 0, j = 0;
  while (i < n && j < m) {
    if (a[i] === b[j]) { ops.push(['=', a[i]]); i++; j++; }
    else if (t[(i + 1) * w + j] >= t[i * w + j + 1]) ops.push(['-', a[i++]]);
    else ops.push(['+', b[j++]]);
  }
  while (i < n) ops.push(['-', a[i++]]);
  while (j < m) ops.push(['+', b[j++]]);
  return ops;
}
const words = s => s.match(/\s+|[^\s]+/g) || [];
function similar(a, b) {
  const x = a.split(/\s+/).filter(Boolean), y = b.split(/\s+/).filter(Boolean);
  if (!x.length || !y.length) return 0;
  return 2 * lcsOps(x, y).filter(o => o[0] === '=').length / (x.length + y.length);
}
function wordDiff(a, b) {
  return lcsOps(words(a), words(b)).map(([op, w]) => op === '=' ? esc(w) : op === '-' ? `<del>${esc(w)}</del>` : `<ins>${esc(w)}</ins>`).join('');
}
// Lines of the older and newer text: unchanged runs fold down to two lines
// of context, and a removed line followed by an added one shows word changes.
function diffHtml(oldText, newText) {
  const ops = lcsOps(oldText.split('\n'), newText.split('\n')), rows = [];
  let add = 0, del = 0;
  for (let k = 0; k < ops.length;) {
    if (ops[k][0] === '=') { rows.push(['same', esc(ops[k][1])]); k++; continue; }
    const dels = [], adds = [];
    while (k < ops.length && ops[k][0] !== '=') (ops[k][0] === '-' ? dels : adds).push(ops[k++][1]);
    del += dels.length; add += adds.length;
    // A removed line pairs with a later added line only when they share most
    // words (a renumbered step, an edited sentence); the rest stand alone.
    let j = 0;
    for (const d of dels) {
      let k = j;
      while (k < adds.length && similar(d, adds[k]) < 0.5) k++;
      if (k === adds.length) { rows.push(['del', esc(d)]); continue; }
      for (const a of adds.slice(j, k)) rows.push(['add', esc(a)]);
      rows.push(['mod', wordDiff(d, adds[k])]); j = k + 1;
    }
    for (const a of adds.slice(j)) rows.push(['add', esc(a)]);
  }
  const keep = rows.map(() => false);
  rows.forEach((r, k) => { if (r[0] !== 'same') for (let d = -2; d <= 2; d++) if (rows[k + d]) keep[k + d] = true; });
  const out = []; let skipped = 0;
  rows.forEach((r, k) => {
    if (keep[k]) { if (skipped) out.push(`<div class="dgap">⋯ ${skipped} unchanged line${skipped === 1 ? '' : 's'}</div>`); skipped = 0; out.push(`<div class="dl ${r[0]}"><span>${r[1] || ' '}</span></div>`); }
    else skipped++;
  });
  if (skipped) out.push(`<div class="dgap">⋯ ${skipped} unchanged line${skipped === 1 ? '' : 's'}</div>`);
  return {html: out.join(''), add, del};
}

/* --------------------------------------------------------------- state */

let P = BOOT.plan;
const S = {v: P ? P.v : 1, view: 'doc', draft: [], kind: 'comment', range: null, anchor: null, sending: false,
  tab: ['glance', 'deep', 'text'].includes(store.get('tab', 'glance')) ? store.get('tab', 'glance') : 'glance', side: store.get('side', true) !== false};
const latest = () => P.versions.length;
const reviewOf = v => [...P.reviews].reverse().find(r => r.v === v) || null;
const editable = () => S.v === latest() && !reviewOf(S.v) && S.view === 'doc';
const draftKey = () => `${P.label}.${P.id}.v${latest()}`;
function loadDraft() { const d = store.get(draftKey(), null); S.draft = Array.isArray(d && d.notes) ? d.notes : []; return d || {}; }
function saveDraft() {
  const overall = $('overall') ? $('overall').value : '';
  store.set(draftKey(), S.draft.length || overall.trim() ? {notes: S.draft, overall} : null);
}
const KIND = {comment: 'Comment', remove: 'Remove', answer: 'Answer', general: 'Whole plan'};
const SOURCE = {file: 'file', message: 'message', 'plan-mode': 'plan mode'};

/* ------------------------------------------------------------- render */

function renderTop() {
  document.title = `${P.label} · ${P.title}`;
  $('lbl').textContent = P.label;
  $('ptitle').textContent = P.title;
  $('vers').innerHTML = P.versions.map(v => `<button data-v="${v.v}" aria-pressed="${v.v === S.v}">v${v.v}</button>`).join('');
  const src = $('srcb');
  src.className = 'srcb' + (P.source === 'plan-mode' ? ' pm' : '');
  src.innerHTML = `<b>${esc(SOURCE[P.source] || P.source)}</b>${esc(P.source === 'plan-mode' ? 'ExitPlanMode' : P.source_name)}`;
  src.title = P.source === 'file' ? P.source_name : '';
  const wt = P.project + (P.worktree ? ' / ' + P.worktree : '');
  $('wpill').textContent = wt; $('wpill').style.setProperty('--h', hue(P.project + '/' + (P.worktree || ''))); $('wpill').title = P.toplevel;
  const who = P.agent === 'claude' ? 'Claude' : P.agent || 'The agent';
  const st = P.status, state = $('state');
  state.className = 'state' + (st === 'approved' ? ' ok' : st === 'changes' ? ' no' : '');
  $('state-t').textContent = st === 'approved' ? `Approved v${latest()}`
    : st === 'changes' ? `Changes requested on v${latest()} · ${who} is revising`
    : P.hook ? `${who} is waiting in plan mode · your decision is its answer`
    : `Waiting for your review · your notes go back to ${who} as a new turn`;
}
function renderDoc() {
  const ver = P.versions[S.v - 1], doc = $('doc'), bar = $('dbar');
  const prev = S.v > 1 ? P.versions[S.v - 2] : null, pic = showsPic();
  document.body.dataset.view = pic ? S.tab : 'text';
  $('vis').hidden = !pic; doc.hidden = pic;
  $('twarn').innerHTML = !pic && ver.has_block && ver.warnings && ver.warnings.length ? warnBanner(ver).replace('class="pwarn"', 'class="pwarn txt"') : '';
  let badge = '';
  if (prev) {
    const d = diffHtml(prev.text, ver.text);
    badge = `<button class="dbadge" id="dtoggle" aria-pressed="${!pic && S.view === 'diff'}">since v${S.v - 1} <b>+${d.add}</b> <s>−${d.del}</s></button>`;
    if (S.view === 'diff' && !pic) { doc.className = 'diff'; doc.innerHTML = d.html; }
  }
  bar.style.maxWidth = pic ? '1080px' : '';
  bar.innerHTML = `<span>v${S.v} · ${esc(hm(ver.at))}${S.v !== latest() ? ' · an older version' : ''}</span><span class="sp"></span>`
    + (editable() ? `<span>${pic ? 'Click a node, a pin or a question to leave a note' : 'Select text to comment on it or remove it'}</span>` : '') + badge;
  if (pic) { if (CSS.highlights) CSS.highlights.clear(); renderPic(); return; }
  if (!(prev && S.view === 'diff')) {
    doc.className = 'md' + (editable() ? ' editable' : '');
    doc.innerHTML = md(ver.text);
    addAnswers(doc);
  }
  paint();
}
// Items listed under a heading that names questions get an answer box.
function questionItems(root) {
  const out = [];
  let inQ = false;
  for (const el of root.children) {
    if (/^H[1-6]$/.test(el.tagName)) inQ = /question/i.test(el.textContent);
    else if (inQ && (el.tagName === 'UL' || el.tagName === 'OL')) for (const li of el.children) out.push(li);
  }
  return out;
}
function addAnswers(root) {
  const review = reviewOf(S.v), notes = editable() ? S.draft : review ? review.notes : [];
  for (const li of questionItems(root)) {
    const q = norm(li.textContent), mine = notes.find(n => n.kind === 'answer' && norm(n.quote) === q);
    const box = document.createElement('div');
    if (editable()) {
      box.className = 'qans';
      box.innerHTML = `<span class="qn">Answer</span><input type="text" placeholder="Your answer…" aria-label="Your answer">`;
      const input = box.querySelector('input');
      input.value = mine ? mine.text : '';
      input.dataset.q = li.textContent.trim();
      input.addEventListener('input', () => setAnswer(input.dataset.q, input.value));
    } else if (mine) {
      box.className = 'qans ro'; box.innerHTML = `<span class="qn">Answer</span><span>${esc(mine.text)}</span>`;
    } else continue;
    li.append(box);
  }
}
function setAnswer(question, text, anchor) {
  const q = norm(question), i = S.draft.findIndex(n => n.kind === 'answer' && norm(n.quote) === q);
  if (!text.trim()) { if (i >= 0) S.draft.splice(i, 1); }
  else if (i >= 0) { S.draft[i].text = text; if (anchor) S.draft[i].anchor = anchor; }
  else S.draft.push({kind: 'answer', quote: question, text, ...(anchor ? {anchor} : {})});
  saveDraft(); renderSide();
}

// Highlights: the text a note marks, found again by its characters with the
// whitespace taken out, so a quote across elements still lands.
function rangeOf(root, quote) {
  const key = String(quote || '').replace(/\s+/g, '');
  if (!key) return null;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {acceptNode: n => n.parentElement.closest('.qans') ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT});
  let flat = '', map = [];
  for (let n; (n = walker.nextNode());) for (let o = 0; o < n.data.length; o++) if (!/\s/.test(n.data[o])) { flat += n.data[o]; map.push([n, o]); }
  const at = flat.indexOf(key);
  if (at < 0) return null;
  const r = document.createRange(), [sn, so] = map[at], [en, eo] = map[at + key.length - 1];
  r.setStart(sn, so); r.setEnd(en, eo + 1);
  return r;
}
function paint() {
  if (!window.CSS || !CSS.highlights) return;
  CSS.highlights.clear();
  if (S.view === 'diff' && S.v > 1) return;
  const review = reviewOf(S.v), notes = editable() ? S.draft : review ? review.notes : [];
  const sets = {comment: [], remove: []};
  for (const n of notes) if (sets[n.kind]) { const r = rangeOf($('doc'), n.quote); if (r) sets[n.kind].push(r); }
  for (const k in sets) if (sets[k].length) CSS.highlights.set('pn-' + k, new Highlight(...sets[k]));
  if (S.range) CSS.highlights.set('pn-sel', new Highlight(S.range));
}

// Where a note on the picture sits, in words.
function anchorHtml(a) {
  if (!a) return '';
  if (a.type === 'node') return `<div class="where">on node <b>${esc(a.label || a.id)}</b> · ${esc(a.diagram === 'before' ? 'Today' : a.diagram === 'after' ? 'After this plan' : 'step ' + String(a.diagram).slice(5))}</div>`;
  if (a.type === 'pin') return `<div class="where">on pin <b>${esc(a.label || a.pin)}</b></div>`;
  return '<div class="where">on its question card</div>';
}
function noteHtml(n, i, opts = {}) {
  const at = n.anchor && n.anchor.type !== 'question';
  return `<div class="note" data-i="${i}" data-quote="${esc(n.quote)}"${n.anchor ? ` data-anchor="${esc(JSON.stringify(n.anchor))}"` : ''}><div class="h"><span class="n ${n.kind}">${opts.num ?? i + 1}</span><span class="k ${n.kind}">${KIND[n.kind]}</span>`
    + (opts.remove ? `<button class="x" data-del="${i}" title="Delete this note" aria-label="Delete note ${i + 1}">×</button>` : '') + '</div>'
    + anchorHtml(n.anchor) + (n.quote && !at ? `<div class="q">“${esc(n.quote)}”</div>` : '') + (n.text ? `<div class="t">${esc(n.text)}</div>` : '') + (opts.res || '') + '</div>';
}
// An earlier note against the text now shown: deterministic, from the text alone.
function checkNote(n, text) {
  if (n.kind === 'general') return '';
  const there = text.includes(norm(n.quote));
  if (n.kind === 'remove') return there ? '<div class="res chk">● Still there. Check it.</div>' : '<div class="res ok">✓ Removed</div>';
  if (n.kind === 'answer') return there ? '<div class="res chk">● The question is still in the plan</div>' : '<div class="res ok">✓ The question changed</div>';
  return there ? '<div class="res chk">● The text you marked is unchanged. Check it.</div>' : `<div class="res ok">✓ The text you marked changed</div>`;
}
function renderSide() {
  const v = S.v, review = reviewOf(v), box = $('notes');
  let h = '';
  if (v === latest() && !review) {
    h += `<h3>Your notes <span>${S.draft.length ? S.draft.length + ' on v' + v : ''}</span></h3>`;
    h += S.draft.length ? S.draft.map((n, i) => noteHtml(n, i, {remove: true})).join('')
      : showsPic() ? '<p class="hint">Click a node or a pin to comment on it or mark it for removal, and answer the questions on their cards. The Text tab takes notes on the text. A note on the whole plan goes below.</p>'
      : '<p class="hint">Select text in the plan to comment on it or mark it for removal. Answer open questions in their boxes. A note on the whole plan goes below.</p>';
  } else if (review) {
    h += `<h3>${review.decision === 'approved' ? 'Approved' : 'Changes requested'} on v${v} <span>${esc(hm(review.at))}</span></h3>`;
    h += review.notes.length ? review.notes.map((n, i) => noteHtml(n, i)).join('') : '<p class="hint">No notes.</p>';
  }
  const before = v > 1 ? reviewOf(v - 1) : null, ck = earlierChecks();
  if (before && ck) {
    const checks = ck.res, ok = ck.ok, chk = ck.chk;
    h += `<h3 style="margin-top:10px">Your notes on v${v - 1} <span>${before.notes.length}</span></h3>`
      + `<div class="sum">${ok ? `<span class="ok">${ok} changed in v${v}</span>` : ''}${chk ? `<span class="chk">${chk} to check</span>` : ''}</div>`
      + before.notes.map((n, i) => noteHtml(n, 'p' + i, {res: checks[i], num: i + 1})).join('');
  }
  box.innerHTML = h;
  renderDecide();
  renderSideToggle();
  if (showsPic()) markNotes();
}
// The notes panel can be hidden to give the picture the whole width; the
// button keeps the note count in view while it is, and says when the newest
// version waits for a decision, since Approve lives in the panel.
function renderSideToggle() {
  const review = reviewOf(S.v), n = S.v === latest() && !review ? S.draft.length : review ? review.notes.length : 0;
  const waits = !S.side && !reviewOf(latest());
  document.body.classList.toggle('noside', !S.side);
  $('sidet').setAttribute('aria-pressed', String(S.side));
  $('sidet').innerHTML = `Notes${n ? `<b>${n}</b>` : ''}${waits ? ' · decide' : ''}`;
}
function setSide(on) {
  S.side = on; store.set('side', on); closePop(); renderSideToggle();
  if (showsPic()) renderDoc();  // redraw the diagrams at the new width
}
function renderDecide() {
  const v = latest(), review = reviewOf(v), d = $('decide');
  const who = P.agent === 'claude' ? 'Claude' : P.agent || 'the agent';
  const gate = `<button class="gate${P.gate ? ' on' : ''}" id="gate" aria-pressed="${P.gate}"><span class="sw"><i></i></span><span><b>Hold edits until I approve</b><br>${P.gate ? `Edit and Write in ${esc(P.worktree || 'this checkout')} are refused while ${P.label} waits` : 'Off. Turn it on to refuse edits until you approve (needs the plan-guard hook)'}</span></button>`;
  if (review) {
    d.innerHTML = review.decision === 'approved'
      ? `<div class="done ok"><b>Approved v${v} · ${esc(hm(review.at))}</b>${P.hook ? `${esc(who)} leaves plan mode and goes ahead.` : `${esc(who)} goes ahead once the approval reaches it as a new turn.`}</div>`
      : `<div class="done no"><b>Changes requested on v${v}</b>Waiting for ${esc(who)} to publish v${v + 1}. It shows up here.</div>${P.gate ? gate : ''}`;
    return;
  }
  if (S.v !== v) { d.innerHTML = `<button class="btn line" data-v="${v}">Review v${v}, the newest</button>`; return; }
  const draft = store.get(draftKey(), {}) || {};
  const n = S.draft.length + (draft.overall && draft.overall.trim() ? 1 : 0);
  const way = P.hook ? `as the answer to ExitPlanMode` : `to ${esc(who)} as a new turn`;
  d.innerHTML = gate + `<textarea id="overall" placeholder="Note on the whole plan…" aria-label="Note on the whole plan"></textarea>`
    + `<div class="row"><button class="btn line" id="approve">Approve</button><button class="btn warn" id="changes"${n ? '' : ' disabled'}>Request changes</button></div>`
    + `<div class="dhint" id="dhint">${n ? `Sends ${n} note${n === 1 ? '' : 's'} ${way}` : 'Request changes needs a note'}</div>`;
  $('overall').value = draft.overall || '';
}

/* -------------------------------------------------------- notes, popover */

function selectionInDoc() {
  const sel = getSelection();
  if (!editable() || !sel.rangeCount || sel.isCollapsed) return null;
  const r = sel.getRangeAt(0);
  if (!$('doc').contains(r.commonAncestorContainer) || r.commonAncestorContainer.parentElement?.closest('.qans')) return null;
  const text = sel.toString().replace(/\s+/g, ' ').trim();
  return text ? {range: r.cloneRange(), text} : null;
}
function openPop(sel) {
  S.range = sel.range; S.quote = sel.text; S.anchor = null; setKind('comment');
  $('pinfo').innerHTML = ''; $('pop').classList.remove('ro');
  const rect = sel.range.getBoundingClientRect(), wrap = $('docw').getBoundingClientRect(), pop = $('pop');
  pop.hidden = false;
  const left = Math.min(Math.max(8, rect.left - wrap.left), wrap.width - pop.offsetWidth - 16);
  pop.style.left = left + 'px';
  pop.style.top = (rect.bottom - wrap.top + $('docw').scrollTop + 8) + 'px';
  $('pquote').textContent = '“' + sel.text + '”';
  $('ptext').value = ''; $('ptext').focus({preventScroll: true});
  getSelection().removeAllRanges(); paint();
}
function closePop() { $('pop').hidden = true; S.range = null; S.anchor = null; $$('#vis .pl-node.sel').forEach(x => x.classList.remove('sel')); paint(); }
function setKind(k) {
  S.kind = k;
  $('pk-comment').setAttribute('aria-pressed', String(k === 'comment'));
  $('pk-remove').setAttribute('aria-pressed', String(k === 'remove'));
  $('ptext').placeholder = k === 'remove' ? 'Why remove it? (optional)' : 'What should change?';
}
function savePop() {
  const text = $('ptext').value.trim();
  if (S.kind === 'comment' && !text) { $('ptext').focus(); return; }
  const onPin = S.anchor && S.anchor.type === 'pin';
  S.draft.push({kind: S.kind, quote: S.quote, text, ...(S.anchor ? {anchor: S.anchor} : {})});
  saveDraft(); closePop(); renderSide(); paint();
  if (onPin && showsPic()) renderPic();
}

/* ------------------------------------------------------------ decide */

async function decide(decision) {
  if (S.sending) return;
  const overall = $('overall') ? $('overall').value.trim() : '';
  const notes = [...S.draft.map(n => ({kind: n.kind, quote: n.quote, text: n.text, ...(n.anchor ? {anchor: n.anchor} : {})}))];
  if (overall) notes.push({kind: 'general', quote: '', text: overall});
  if (decision === 'changes' && !notes.length) return;
  S.sending = true;
  try {
    const r = await fetch(`/api/plans/${P.label}/decide`, {method: 'POST', headers: W, body: JSON.stringify({v: latest(), decision, notes})});
    const out = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(out.error || r.statusText);
    store.set(draftKey(), null); S.draft = [];
    const who = P.agent === 'claude' ? 'Claude' : P.agent || 'the agent';
    const d = out.delivery;
    if (out.via === 'hook' && !d) toast(decision === 'approved' ? `Approved · ${esc(who)} leaves plan mode` : `Sent your notes as the answer to ExitPlanMode`);
    else if (d && d.sent) toast(`${decision === 'approved' ? 'Approved' : 'Sent your notes'} · handed to the agent in <b>${esc(d.worktree)}</b>`);
    else { await copyText(out.prompt); toast(`Saved · the prompt is copied: paste it to the agent${d ? ' (' + esc(d.reason) + ')' : ''}`, 5000); }
    await refresh(true);
  } catch (e) { toast('Could not send: ' + esc(e.message), 4000); }
  finally { S.sending = false; }
}
async function setGate(on) {
  try {
    const r = await fetch(`/api/plans/${P.label}/gate`, {method: 'POST', headers: W, body: JSON.stringify({gate: on})});
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || r.statusText);
    P.gate = on; renderDecide();
    toast(on ? `Edits held until you approve ${P.label}` : `Edits are no longer held for ${P.label}`);
  } catch (e) { toast('Could not change it: ' + esc(e.message)); }
}

/* ------------------------------------------------------------- picture */

// A plan whose markdown ends in a ```whiteboard block gets a picture, drawn
// here: 30 s (the goal, the before/after diagrams with the top pins, up to
// three open questions as cards) and Deep (every pin, one chapter per step).
// The server parses and checks the block. Mermaid loads only for such a plan,
// from the pinned file the whiteboard report uses.
const MERMAID = ['https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.min.js', 'sha384-EOXBFmc3gx5mb+vn0vPvvGqACToJD24hhacX5Yx+8NUUQrHIle/Qi5Bg9o3zKwW2'];
const MAX_Q30 = 3, SVGNS = 'http://www.w3.org/2000/svg';
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
let mermaidP = null, PIC = null, picGen = 0;
function loadMermaid() {
  if (window.mermaid) return Promise.resolve(window.mermaid);
  if (!mermaidP) mermaidP = new Promise((ok, no) => {
    const s = document.createElement('script');
    s.src = MERMAID[0]; s.integrity = MERMAID[1]; s.crossOrigin = 'anonymous';
    s.onload = () => ok(window.mermaid); s.onerror = () => { mermaidP = null; no(new Error('Mermaid did not load from cdn.jsdelivr.net')); };
    document.head.append(s);
  });
  return mermaidP;
}
const verOf = v => P.versions[v - 1];
const hasPic = () => !!verOf(S.v).spec;
const showsPic = () => hasPic() && S.tab !== 'text';
const pinKey = p => String(p.id || p.label || '');
const RANKS = {low: 1, medium: 2, high: 3};

function pinsOf(spec) {
  const out = [];
  if (!spec) return out;
  const arch = spec.architecture || {};
  for (const k of ['before', 'after']) for (const p of (arch[k] && arch[k].pins) || []) if (p && typeof p === 'object') out.push({...p, at: k});
  (spec.steps || []).forEach((s, i) => {
    if (!s || typeof s !== 'object') return;
    const at = 'step:' + (s.id || i + 1);
    for (const p of (s.diagram && s.diagram.pins) || []) if (p && typeof p === 'object') out.push({...p, at});
    for (const p of s.pins || []) if (p && typeof p === 'object') out.push({...p, at, loose: true});
  });
  return out;
}
// Pin numbers stay put from one version to the next: Q1, Q2… for questions, 1, 2… for the rest.
function pinBadges() {
  const b = {}; let n = 0, q = 0;
  for (let v = 1; v <= S.v; v++) for (const p of pinsOf(verOf(v).spec)) { const k = pinKey(p); if (!(k in b)) b[k] = p.kind === 'question' ? 'Q' + (++q) : String(++n); }
  return b;
}
const pinRev = p => (PIC && PIC.diff && PIC.diff.pins && PIC.diff.pins[pinKey(p)]) || '';
const pinClass = p => p.kind === 'question' ? 'pc-question' : pinRev(p) === 'answered' || p.kind === 'decision' ? 'pc-decision' : 'pc-' + (RANKS[p.level] ? p.level : 'medium');
const pinKind = p => p.kind === 'risk' ? `${RANKS[p.level] ? p.level : 'medium'} risk` : p.kind === 'question' ? 'open question'
  : `decision${p.basis === 'documented' || pinRev(p) === 'answered' ? ' · your answer' : p.basis ? ' · ' + p.basis : ''}`;
const pinBadge = p => `<span class="pn ${pinClass(p)}${p.kind === 'decision' ? ' sq' : ''}" data-pin="${esc(pinKey(p))}" title="${esc(p.label || '')}">${esc(PIC.B[pinKey(p)] || '?')}</span>`;
const revTag = p => { const r = pinRev(p); return r ? `<span class="rtag">v${S.v}: ${esc(r)}</span>` : ''; };

// Node ids and labels in a Mermaid source; the server's mermaid_nodes, ported.
const MWORDS = new Set('flowchart graph td tb bt lr rl subgraph end classdef class style click linkstyle direction statediagram statediagram-v2 state note as of left right over sequencediagram participant actor alt else opt loop par and rect critical break autonumber activate deactivate'.split(' '));
const FLOW_NODE = /(?<![\w-])([A-Za-z_][\w-]*)\s*(?:\(\[|\[\[|\[\(|\(\(|\{\{|\[|\(|\{|>)\s*"?([^"\])}\n|]*?)"?\s*(?:\]\)|\]\]|\)\]|\)\)|\}\}|\]|\)|\})/g;
function mermaidNodes(src) {
  src = String(src || '');
  const head = (src.trim().split('\n')[0].trim().split(/\s+/)[0] || '').toLowerCase(), out = new Map();
  if (head === 'sequencediagram') {
    for (const m of src.matchAll(/^\s*(?:participant|actor)\s+([\w-]+)(?:\s+as\s+(.+?))?\s*$/gm)) out.set(m[1], (m[2] || m[1]).trim());
    return out;
  }
  if (head.startsWith('statediagram')) {
    for (const m of src.matchAll(/^\s*state\s+"([^"]+)"\s+as\s+([\w-]+)/gm)) out.set(m[2], m[1]);
    for (const m of src.matchAll(/^\s*(\[\*\]|[\w-]+)\s*-->\s*(\[\*\]|[\w-]+)/gm)) for (const s of [m[1], m[2]]) if (s !== '[*]' && !out.has(s)) out.set(s, s);
    return out;
  }
  const body = (src.includes('\n') ? src.slice(src.indexOf('\n') + 1) : '').replace(/\|[^|\n]*\|/g, ' ').replace(/-[-.]\s+[^-\n>]+?\s+-?[-.]+>/g, ' --> ');
  for (const m of body.matchAll(FLOW_NODE)) if (!MWORDS.has(m[1].toLowerCase()) && !out.has(m[1])) out.set(m[1], m[2].trim() || m[1]);
  for (let line of body.split('\n')) {
    line = line.split('%%')[0].replace(/:::[\w-]+/g, '').trim();
    if (!line || /^(classdef|class|style|click|linkstyle|subgraph|direction)\b/i.test(line)) continue;
    for (const m of line.replace(FLOW_NODE, '$1').matchAll(/(?<![\w"[({>-])([A-Za-z_][\w-]*)(?![\w[({>"-])/g))
      if (!MWORDS.has(m[1].toLowerCase()) && !out.has(m[1])) out.set(m[1], m[1]);
  }
  return out;
}
const findNode = (nodes, ref) => { const k = norm(ref); for (const [id, label] of nodes) if (k === id.toLowerCase() || k === norm(label)) return id; return null; };
const byNode = (map, nodes, id) => { if (!map || typeof map !== 'object') return undefined; for (const k of Object.keys(map)) if (findNode(nodes, k) === id) return map[k]; return undefined; };
const nodeClass = (src, id) => ((String(src).match(new RegExp(`(?<![\\w-])${id.replace(/[-]/g, '\\-')}(?:\\s*[\\[({>]+[^\\])}\\n]*[\\])}]+)?:::([\\w-]+)`)) || [])[1] || '');

function diagramsOf(spec) {
  const out = [], arch = spec.architecture || {};
  for (const k of ['before', 'after']) if (arch[k] && typeof arch[k] === 'object') out.push([k, arch[k]]);
  (spec.steps || []).forEach((s, i) => { if (s && s.diagram && typeof s.diagram === 'object') out.push(['step:' + (s.id || i + 1), s.diagram]); });
  return out;
}
const diagramTitle = (key, d) => (d && d.title) || (key === 'before' ? 'Today' : key === 'after' ? 'After this plan' : 'How it works');
const refLink = ref => {
  const r = String(ref || '').trim(), isNew = r.startsWith('+'), [file, sym = ''] = r.replace(/^\+/, '').split('::');
  const path = file.replace(/:L?\d+(?:-\d+)?$/, ''), name = sym.replace(/:L?\d+(?:-\d+)?$/, '');
  const at = (r.match(/:L?(\d+)(?:-\d+)?$/) || [])[1] || (name && (verOf(S.v).lines || {})[`${path}::${name}`]) || '';
  return {path, name, isNew, line: at ? +at : 0, text: path + (at ? ':' + at : '')};
};
// The plan's Open questions, as the Text tab lists them: what a question pin's `ask` counts.
function openQuestions(text) { const tmp = document.createElement('div'); tmp.innerHTML = md(text); return questionItems(tmp).map(li => li.textContent.trim()); }
function sectionText(text, heading) {
  const lines = text.split('\n'), k = norm(heading);
  const at = lines.findIndex(l => { const m = l.match(/^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$/); return m && norm(m[2]) === k; });
  if (at < 0) return '';
  const level = lines[at].trim().match(/^#+/)[0].length, out = [];
  for (const l of lines.slice(at + 1)) { const m = l.match(/^\s{0,3}(#{1,6})\s/); if (m && m[1].length <= level) break; out.push(l); }
  return out.join('\n').trim();
}
const visibleNotes = () => editable() ? S.draft : (reviewOf(S.v) || {notes: []}).notes;

function renderPic() {
  const ver = verOf(S.v), spec = ver.spec, gen = ++picGen;
  PIC = {spec, diff: ver.diff, prev: S.v > 1 ? verOf(S.v - 1).spec : null, dg: [], gen};
  PIC.B = pinBadges();
  const pins = pinsOf(spec), questions = pins.filter(p => p.kind === 'question' || pinRev(p) === 'answered');
  const archPins = pins.filter(p => p.at === 'before' || p.at === 'after');
  const top = archPins.filter(p => p.top && p.kind !== 'question' && pinRev(p) !== 'answered').slice(0, 2);
  PIC.shown30 = new Set([...top, ...questions.slice(0, MAX_Q30)].map(pinKey));
  PIC.oq = openQuestions(ver.text);
  const steps = (spec.steps || []).filter(s => s && typeof s === 'object'), fp = ver.footprint || [];
  const more = pins.filter(p => !PIC.shown30.has(pinKey(p))).length;
  let h = warnBanner(ver);
  h += `<div class="pcard strip"><span class="call">${S.v > 1 ? 'Review v' + S.v : 'Your review'}</span><p class="goal">${inline(spec.goal || P.title)}</p>
    <div class="tally">${questions.length ? `${questions.map(pinBadge).join(' ')}<span class="qn">${questions.every(p => pinRev(p) === 'answered') ? 'answered' : `${questions.filter(p => p.kind === 'question').length} question${questions.length === 1 ? '' : 's'} for you`}</span><span class="sep"></span>` : ''}
      ${top.length ? `${top.map(pinBadge).join(' ')}<span>top risk${top.length > 1 ? 's' : ''}</span>` : ''}${more ? `<button class="rchip" data-tab="deep">+${more} pin${more === 1 ? '' : 's'} in Deep</button>` : ''}<span class="sep"></span>
      <span>${steps.length ? `${steps.length} step${steps.length === 1 ? '' : 's'} · ` : ''}${fp.length} file${fp.length === 1 ? '' : 's'}${fp.filter(f => f.change === 'added').length ? `, ${fp.filter(f => f.change === 'added').length} new` : ''}</span></div></div>`;
  if (PIC.diff && PIC.prev) h += revStrip(pins);
  const arch = spec.architecture || {};
  const archList = key => archPins.filter(p => p.at === key && p.kind !== 'question' && pinRev(p) !== 'answered');
  h += `<div class="arch${arch.before ? '' : ' one'}">${arch.before ? dgCard('before', arch.before, {list: archList('before')}) : ''}${dgCard('after', arch.after, {tag: 'v' + S.v, list: archList('after')})}</div>`;
  h += `<div class="pcards">${top.map(riskCard).join('')}${questions.slice(0, MAX_Q30).map(qCard).join('')}</div>`;
  if (questions.length > MAX_Q30) h += `<div class="pcards" data-tier="deep">${questions.slice(MAX_Q30).map(qCard).join('')}</div>`;
  if (fp.length) h += footprint(fp);
  if (S.tab === 'glance' && steps.length) h += `<div class="next"><span><b>Deep</b> adds ${steps.length} step${steps.length === 1 ? '' : 's'}${more ? ` and ${more} more pin${more === 1 ? '' : 's'}` : ''}</span><button data-tab="deep">Open Deep →</button></div>`;
  if (S.tab === 'deep' && steps.length) h += `<div class="steps"><h4>Steps</h4>${steps.map((s, i) => stepHtml(s, i, steps.length, pins)).join('')}</div>`;
  $('vis').innerHTML = h;
  drawPic(gen);
}
function warnBanner(ver) {
  const w = ver.warnings || [];
  if (!w.length) return '';
  return `<details class="pwarn"><summary>${ver.spec ? `The picture has ${w.length} problem${w.length === 1 ? '' : 's'}; it is drawn as far as it goes` : 'The whiteboard block could not be drawn; this is the text'}</summary><ul>${w.map(x => `<li>${esc(x)}</li>`).join('')}</ul></details>`;
}
function revStrip(pins) {
  const t = {a: 0, d: 0, c: 0}, redrawn = [];
  for (const [key, r] of Object.entries(PIC.diff.diagrams || {})) {
    t.a += (r.added || []).length; t.d += (r.removed || []).length; t.c += (r.changed || []).length;
    if (key.startsWith('step:') && (r.redrawn || r.new)) redrawn.push(key.slice(5));
  }
  const answered = pins.filter(p => pinRev(p) === 'answered'), other = pins.filter(p => pinRev(p) && pinRev(p) !== 'answered');
  const td = diffHtml(verOf(S.v - 1).text, verOf(S.v).text), ck = earlierChecks();
  return `<div class="revs"><b>Since v${S.v - 1}</b><span class="rchip">nodes <span class="a">+${t.a}</span> <span class="d">−${t.d}</span> <span class="c">~${t.c}</span></span>
    ${answered.length ? `<span class="rchip">${answered.map(p => esc(PIC.B[pinKey(p)])).join(' ')} answered</span>` : ''}
    ${other.map(p => `<span class="rchip">pin ${esc(PIC.B[pinKey(p)])} ${esc(pinRev(p))}</span>`).join('')}
    ${redrawn.length ? `<span class="rchip">step${redrawn.length > 1 ? 's' : ''} ${redrawn.map(esc).join(', ')} redrawn</span>` : ''}
    <button class="rchip" id="totext">text <span class="a">+${td.add}</span> <span class="d">−${td.del}</span></button>
    ${ck ? `<span class="rchip ${ck.chk ? 'chk' : 'ok'}" style="margin-left:auto">${ck.chk ? '● ' : '✓ '}${ck.ok} of ${ck.n} notes addressed</span>` : ''}</div>`;
}
function pinList(pins) {
  if (!pins.length) return '';
  return `<ul class="plist" data-tier="deep">${pins.map(p => `<li class="${pinClass(p)}" data-pin="${esc(pinKey(p))}">${pinBadge(p)}
    <div><b>${inline(p.label || '')}</b><span class="k">${esc(pinKind(p))}</span> <span class="t">${inline(p.text || '')}</span>${revTag(p)}${noteMark('pin', pinKey(p))}</div></li>`).join('')}</ul>`;
}
const noteMark = (type, key) => visibleNotes().map((n, i) => n.anchor && n.anchor.type === type && n.anchor.pin === key ? `<span class="mine">✎${i + 1}</span>` : '').join('');
function riskCard(p) {
  return `<div class="pcard qc ${pinClass(p)}" data-pin="${esc(pinKey(p))}"><div class="qh">${pinBadge(p)}<b>${inline(p.label || '')}</b></div>
    <div class="on"><span class="k" style="margin:0">${esc(pinKind(p))}</span>${p.node ? ` on <code>${esc(p.node)}</code>` : ''}</div><div class="body">${inline(p.text || '')}${revTag(p)}${noteMark('pin', pinKey(p))}</div></div>`;
}
const questionQuote = p => (Number.isInteger(p.ask) && PIC.oq[p.ask - 1]) || p.label || '';
// A question's options as {label, description, rec}, the recommended one first.
function questionOptions(p) {
  const opts = (Array.isArray(p.options) ? p.options : []).map(o => typeof o === 'string' ? {label: o} : o && typeof o === 'object' ? {label: String(o.label || ''), description: String(o.description || '')} : {label: ''})
    .filter(o => o.label.trim()).map(o => ({...o, rec: !!p.recommended && norm(o.label) === norm(p.recommended)}));
  return [...opts.filter(o => o.rec), ...opts.filter(o => !o.rec)];
}
function qCard(p) {
  const key = pinKey(p), tier = PIC.shown30.has(key) ? '' : ' data-tier="deep"';
  if (pinRev(p) === 'answered') {
    const was = pinsOf(PIC.prev).find(x => pinKey(x) === key) || {};
    return `<div class="pcard qc done"${tier} data-pin="${esc(key)}"><div class="qh">${pinBadge(p)}<b>${inline(p.label || '')}</b></div>
      <div class="on">was: ${esc(was.label || '')}</div><div class="body">${inline(p.text || '')}${revTag(p)}</div></div>`;
  }
  const quote = questionQuote(p), mine = visibleNotes().find(n => n.kind === 'answer' && norm(n.quote) === norm(quote));
  const opts = questionOptions(p).map(o => `<button class="opt${o.rec ? ' rec' : ''}" data-opt="${esc(o.label)}" aria-pressed="${!!mine && norm(mine.text).startsWith(norm(o.label))}"${editable() ? '' : ' disabled'}><span class="r"></span>
    <span><span class="l">${inline(o.label)}${o.rec ? '<span class="rec-tag">Recommended</span>' : ''}</span>${o.description ? `<span class="d">${inline(o.description)}</span>` : ''}</span></button>`).join('');
  const box = editable() ? `<input type="text" data-q="${esc(key)}" placeholder="${opts ? 'Or answer in your own words…' : 'Your answer…'}" aria-label="Your answer to ${esc(PIC.B[key])}" value="${esc(mine ? mine.text : '')}">`
    : mine ? `<div class="ans"><span>Your answer:</span> ${esc(mine.text)}</div>` : '';
  return `<div class="pcard qc pc-question"${tier} data-pin="${esc(key)}"><div class="qh">${pinBadge(p)}<b>${inline(p.label || '')}</b></div>
    <div class="on">${p.node ? `on <code>${esc(p.node)}</code> in the picture` : 'open question'}</div>${opts ? `<div class="opts">${opts}</div>` : ''}${box}</div>`;
}
function footprint(fp) {
  return `<div class="pcard" style="margin-top:12px"><div class="fh"><b>Footprint</b><span class="hint">files the plan touches, sized by how many steps touch each</span>
    <span class="legend"><span><i class="lsw" style="--fc:color-mix(in srgb,var(--c0) 30%,var(--panel))"></i>logic</span><span><i class="lsw" style="--fc:color-mix(in srgb,var(--c1) 30%,var(--panel))"></i>tests</span><span><i class="lsw" style="--fc:color-mix(in srgb,var(--c4) 22%,var(--panel))"></i>docs</span><span><i class="lsw" style="background:transparent;border:2px solid var(--add)"></i>new file</span></span></div>
    <div class="fmap">${fp.map(f => `<div class="tf r-${esc(f.role)}${f.change === 'added' ? ' new' : ''}" style="--w:${Math.max(1, f.steps)}" title="${esc(f.path)} · ${f.steps} step${f.steps === 1 ? '' : 's'}" data-copy="${esc(f.path)}"><span>${esc(f.path.split('/').pop())}</span>
      <small>${f.change === 'added' ? '<em>new</em> · ' : f.change === 'removed' ? 'removed · ' : ''}${f.steps} step${f.steps === 1 ? '' : 's'}</small></div>`).join('')}</div></div>`;
}
function stepHtml(s, i, n, pins) {
  const key = 'step:' + (s.id || i + 1), listed = (s.pins || []).filter(x => typeof x === 'string');
  const own = pins.filter(p => (p.at === key || (listed.includes(pinKey(p)) && p.at !== key)) && p.kind !== 'question' && pinRev(p) !== 'answered');
  const risk = RANKS[s.risk] ? s.risk : '';
  const touch = (s.touches || []).map(r => { const l = refLink(r), ch = l.isNew ? 'added' : 'changed';
    return `<li><button class="${ch}" data-copy="${esc(l.text)}" title="Copy ${esc(l.text)}"><small>${l.isNew ? 'new' : 'changes'}</small>${esc(l.path.split('/').pop())}${l.name ? ' · ' + esc(l.name) : ''}${l.line ? ':' + l.line : ''}</button></li>`; }).join('');
  let body;
  if (s.diagram && typeof s.diagram === 'object') body = dgCard(key, s.diagram, {caption: s.caption, list: own});
  else {
    const text = s.section ? sectionText(verOf(S.v).text, s.section) : '';
    body = `<div class="pcard">${text || s.caption ? `<div class="stext md">${text ? md(text) : `<p>${inline(s.caption)}</p>`}</div>` : ''}${own.length ? pinList(own) : ''}</div>`;
  }
  return `<section class="step" id="st-${esc(s.id || i + 1)}"><div class="eye">Step ${i + 1} of ${n}${risk ? ` <span class="rb pc-${risk}">${risk} risk</span>` : ''}${s.section ? `<a data-section="${esc(s.section)}">§ ${esc(s.section)}</a>` : ''}</div>
    <h3>${inline(s.title || s.section || 'Step ' + (i + 1))}</h3>${body}${touch ? `<ul class="touch"><li class="lead">Touches</li>${touch}</ul>` : ''}</section>`;
}
function dgCard(key, d, o = {}) {
  const n = PIC.dg.length; PIC.dg.push({key, d});
  const status = /:::(added|changed|removed)\b/.test(String(d.mermaid || ''));
  const r = PIC.diff && PIC.diff.diagrams && PIC.diff.diagrams[key], rev = r && ((r.added || []).length + (r.removed || []).length + (r.changed || []).length);
  const legend = status || rev ? `<div class="legend">${status ? '<span><i class="lsw st-added"></i>new</span><span><i class="lsw st-changed"></i>changed</span><span><i class="lsw st-removed"></i>removed</span>' : ''}${rev ? `<span class="rv"><i>v${S.v}</i>changed since v${S.v - 1}</span><span class="rv"><i class="gone">v${S.v - 1}</i>dropped in v${S.v}</span>` : ''}</div>` : '';
  return `<div class="pcard dg" data-n="${n}"><header>${esc(diagramTitle(key, d))}${o.tag ? `<span class="tag">${esc(o.tag)}</span>` : ''}${editable() ? '<span class="hint">click a node to comment</span>' : ''}<button class="enl" data-enlarge="${n}" title="The whole diagram at full size">Enlarge</button></header>
    <div class="canvas" id="pdg-${n}"><span class="wait">Drawing…</span></div>${legend}${o.caption ? `<div class="caption">${inline(o.caption)}</div>` : ''}${o.list ? pinList(o.list) : ''}</div>`;
}
// Nodes the new version dropped come back as ghosts, with their old edges dotted.
function withGhosts(key, d) {
  const r = PIC.diff && PIC.diff.diagrams && PIC.diff.diagrams[key], prev = PIC.prev && diagramsOf(PIC.prev).find(([k]) => k === key);
  const src = String(d.mermaid || '');
  if (!r || !prev || !(r.removed || []).length || !/^\s*(flowchart|graph)\b/.test(src)) return src;
  const extra = [];
  for (const {id} of r.removed) {
    const ghost = 'ghost_' + id, re = new RegExp(`(?<![\\w-])${id}(?![\\w-])`);
    for (const line of String(prev[1].mermaid).split('\n').slice(1)) {
      if (!re.test(line) || !/-->|-\.->/.test(line)) continue;
      extra.push(line.replace(/-\.->|-->/g, '-.-').replace(/\|[^|]*\|/g, '').replace(/:::[\w-]+/g, '')
        .replace(new RegExp(`(?<![\\w-])${id}(?![\\w-])(\\s*\\["[^"]*"\\]|\\s*\\[[^\\]]*\\])?`), (m, shape) => `${ghost}${shape || ''}:::gone`));
    }
  }
  return src + '\n' + extra.join('\n');
}
function nodeGroups(svg, label) {
  const k = norm(label), gs = [];
  for (const e of svg.querySelectorAll('text, tspan, span, p, div')) {
    if ((e.children.length && e.tagName !== 'text') || norm(e.textContent) !== k) continue;
    const g = e.closest('g.node') || e.closest('g');
    if (g && !gs.includes(g)) gs.push(g);
  }
  return gs;
}
function mark(g, cls, html) { const m = document.createElementNS(SVGNS, 'g'); m.setAttribute('class', cls); m.innerHTML = html; g.appendChild(m); return m; }
const svgScale = svg => { const vb = svg.viewBox.baseVal, w = svg.getBoundingClientRect().width; return vb && vb.width && w ? Math.max(1, vb.width / w) : 1; };
function fitViewBox(svg) {  // from the whiteboard template: keep corner marks inside the picture
  const vb = svg.viewBox.baseVal; if (!vb || !vb.width) return;
  const bb = svg.getBBox(), pad = 6;
  const x0 = Math.min(vb.x, bb.x - pad), y0 = Math.min(vb.y, bb.y - pad);
  const x1 = Math.max(vb.x + vb.width, bb.x + bb.width + pad), y1 = Math.max(vb.y + vb.height, bb.y + bb.height + pad);
  svg.setAttribute('viewBox', `${x0} ${y0} ${x1 - x0} ${y1 - y0}`);
  if (svg.style.maxWidth) svg.style.maxWidth = `${x1 - x0}px`;
}
function attach(svg, key, d) {
  const nodes = mermaidNodes(d.mermaid), k = svgScale(svg);
  for (const [id, label] of nodes) nodeGroups(svg, label).forEach((g, i) => { g.classList.add('pl-node'); g.dataset.node = key + '|' + id; if (i) g.dataset.dup = '1'; });
  const pins = pinsOf(PIC.spec).filter(p => p.at === key && !p.loose && p.node);
  const on = {};
  for (const p of pins) { const id = findNode(nodes, p.node); if (id) (on[id] ||= []).push(p); }
  for (const [id, list] of Object.entries(on)) {
    const g = svg.querySelector(`.pl-node[data-node="${CSS.escape(key + '|' + id)}"]:not([data-dup])`); if (!g) continue;
    const bb = g.getBBox(); let x = bb.x + bb.width - 2;
    for (const p of list) {
      const label = PIC.B[pinKey(p)] || '?', w = (label.length > 1 ? 28 : 23) * Math.min(k, 1.6), cy = bb.y + 1, r = w / 2;
      const shape = p.kind === 'decision' || pinRev(p) === 'answered' ? `<rect x="${x - r}" y="${cy - r * .92}" width="${w}" height="${r * 1.84}" rx="5"/>`
        : label.length > 1 ? `<rect x="${x - r}" y="${cy - r * .8}" width="${w}" height="${r * 1.6}" rx="${r * .8}"/>` : `<circle cx="${x}" cy="${cy}" r="${r}"/>`;
      const m = mark(g, `pinmark ${pinClass(p)}`, shape + `<text x="${x}" y="${cy}" text-anchor="middle" dominant-baseline="central" style="font-size:${12 * Math.min(k, 1.6)}px">${esc(label)}</text>`);
      m.dataset.pin = pinKey(p); if (!PIC.shown30.has(pinKey(p))) m.dataset.tier = 'deep';
      x -= w + 3;
    }
  }
  const r = PIC.diff && PIC.diff.diagrams && PIC.diff.diagrams[key];
  if (r) {
    const tag = (label, kind) => {
      const g = nodeGroups(svg, label)[0]; if (!g) return;
      const bb = g.getBBox(), t = `${kind === 'removed' ? 'dropped' : kind === 'added' ? 'new' : 'changed'} in v${S.v}`;
      const fs = 10.5 * k, h = fs * 1.6, w = t.length * fs * .58 + fs, x = bb.x + 2, y = bb.y - h * .6;
      mark(g, 'revmark' + (kind === 'removed' ? ' gone' : ''), `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="4"/><text x="${x + w / 2}" y="${y + h / 2}" text-anchor="middle" dominant-baseline="central" style="font-size:${fs}px">${t}</text>`);
      if (kind === 'added') g.classList.add('revnew');
    };
    (r.added || []).forEach(l => tag(l, 'added')); (r.changed || []).forEach(l => tag(l, 'changed')); (r.removed || []).forEach(x => tag(x.label, 'removed'));
  }
  fitViewBox(svg);
}
// Mermaid fits a diagram to its panel by shrinking it, labels and all. Below
// MIN_SCALE the labels get hard to read (Mermaid draws them at 16px), so at 30 s a
// top-down flowchart that is too tall is tried left to right, and whatever
// is still too big is drawn at MIN_SCALE in a panel that scrolls. Enlarge
// shows any diagram at full size.
const MIN_SCALE = 0.8;
const drawnScale = svg => { const vb = svg.viewBox.baseVal, r = svg.getBoundingClientRect(); return vb && vb.width && r.width ? Math.min(r.width / vb.width, r.height / vb.height) : 1; };
async function drawReadable(mm, el, id, src, flip) {
  el.classList.remove('wide');
  el.innerHTML = (await mm.render(id, src)).svg;
  const svg = el.querySelector('svg'), k = drawnScale(svg);
  const cap = parseFloat(getComputedStyle(svg).maxHeight), TD = /^(\s*(?:flowchart|graph))\s+(TD|TB)\b/i;
  if (flip && k < MIN_SCALE && cap && svg.getBoundingClientRect().height >= cap - 1 && TD.test(src)) {
    const first = el.innerHTML;
    el.innerHTML = (await mm.render(id + '-lr', src.replace(TD, '$1 LR'))).svg;
    if (drawnScale(el.querySelector('svg')) <= k) el.innerHTML = first;
  }
  return el.querySelector('svg');
}
// Draw at scale k exactly; the panel scrolls if that is bigger than it.
function drawAt(el, svg, k) {
  const vb = svg.viewBox.baseVal;
  svg.removeAttribute('width');
  Object.assign(svg.style, {width: vb.width * k + 'px', height: vb.height * k + 'px', maxWidth: 'none', maxHeight: 'none'});
  el.classList.add('wide');
}
// Below MIN_SCALE, draw at MIN_SCALE and let the panel scroll.
function keepReadable(el, svg) { if (drawnScale(svg) < MIN_SCALE) drawAt(el, svg, MIN_SCALE); }
// Today and After are read side by side, so they share one scale: the
// largest at which both fit, but not below ARCH_MIN.
const ARCH_MIN = 0.7;
function sameScale(pair) {
  const k = Math.min(1, ...pair.map(([, svg]) => drawnScale(svg)));
  for (const [el, svg] of pair) drawAt(el, svg, Math.max(ARCH_MIN, k));
}
// Today and After share the row by the width each needs, within 35-65%.
function shareArch() {
  const ws = ['before', 'after'].map(k => { const i = PIC.dg.findIndex(x => x.key === k), svg = i >= 0 && $('pdg-' + i) && $('pdg-' + i).querySelector('svg'); return svg ? svg.viewBox.baseVal.width : 0; });
  const arch = $('vis').querySelector('.arch');
  if (!arch || !ws[0] || !ws[1]) return;
  const f = Math.min(.65, Math.max(.35, ws[0] / (ws[0] + ws[1])));
  arch.style.gridTemplateColumns = `minmax(0, ${f}fr) minmax(0, ${1 - f}fr)`;
}
// The Plans tab shows each plan's After diagram on its card. The tab
// doesn't load Mermaid, so this page draws it once per version and saves a
// PNG. Its labels are plain SVG text: a canvas drawn from HTML labels
// (foreignObject) can't be exported. The grey and the status colours read
// on the tab's light and dark backgrounds alike.
const THUMB_H = 300, THUMB_W = 1000;  // pixels; the card shows it 150px tall
const thumbsTried = new Set();
async function saveThumb(mm) {
  const ver = verOf(S.v), after = ver.spec && ver.spec.architecture && ver.spec.architecture.after;
  if (!after || ver.thumb || thumbsTried.has(S.v)) return;
  thumbsTried.add(S.v);
  const box = document.createElement('div');
  box.style.cssText = 'position:fixed;left:-10000px;top:0;width:2000px';
  document.body.append(box);
  try {
    const grey = '#8a8a84';
    mm.initialize({startOnLoad: false, securityLevel: 'strict', theme: 'base', htmlLabels: false, fontFamily: 'system-ui, sans-serif',
      flowchart: {htmlLabels: false, useMaxWidth: false}, sequence: {useMaxWidth: false},
      themeVariables: {background: 'transparent', primaryColor: grey + '22', primaryBorderColor: grey, primaryTextColor: grey, secondaryColor: grey + '22',
        tertiaryColor: grey + '11', lineColor: grey, textColor: grey, edgeLabelBackground: 'transparent', fontSize: '16px'}});
    let src = String(after.mermaid || '');
    if (/^\s*(flowchart|graph)\b/.test(src)) src += '\n  classDef added fill:#2f9e5a33,stroke:#2f9e5a,stroke-width:2px\n  classDef changed fill:#d4880f33,stroke:#d4880f,stroke-width:2px\n  classDef removed fill:#d6453a22,stroke:#d6453a,stroke-dasharray:4 3';
    box.innerHTML = (await mm.render(`pthumb-${S.v}-${Date.now()}`, src)).svg;
    const svg = box.querySelector('svg'), vb = svg.viewBox.baseVal;
    const k = Math.min(THUMB_H / vb.height, THUMB_W / vb.width), w = Math.max(1, Math.round(vb.width * k)), h = Math.max(1, Math.round(vb.height * k));
    svg.removeAttribute('style'); svg.setAttribute('width', w); svg.setAttribute('height', h);
    const img = new Image();
    img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(new XMLSerializer().serializeToString(svg));
    await img.decode();
    const canvas = document.createElement('canvas'); canvas.width = w; canvas.height = h;
    canvas.getContext('2d').drawImage(img, 0, 0, w, h);
    const png = await new Promise(ok => canvas.toBlob(ok, 'image/png'));
    const r = await fetch(`/api/plans/${P.label}/thumb?v=${S.v}`, {method: 'POST', headers: {...W, 'Content-Type': 'image/png'}, body: png});
    if (r.ok) ver.thumb = true;
  } catch {
    // No thumbnail: the card keeps its text.
  } finally { box.remove(); }
}
function enlarge(n) {
  const svg = $('pdg-' + n) && $('pdg-' + n).querySelector('svg'); if (!svg) return;
  let box = $('enlarge');
  if (!box) { box = document.createElement('div'); box.id = 'enlarge'; box.hidden = true; document.body.append(box);
    box.addEventListener('click', e => { if (e.target.closest('[data-close]')) box.hidden = true; }); }
  const copy = svg.cloneNode(true), vb = svg.viewBox.baseVal;
  copy.removeAttribute('style'); copy.setAttribute('width', vb.width); copy.setAttribute('height', vb.height);
  box.innerHTML = `<header><span>${esc(diagramTitle(PIC.dg[n].key, PIC.dg[n].d))}</span><button data-close>Close <kbd>esc</kbd></button></header>`;
  box.append(copy); box.hidden = false;
}
function markNotes() {
  if (!PIC) return;
  $$('#vis .notemark').forEach(m => m.remove());
  visibleNotes().forEach((n, i) => {
    const a = n.anchor; if (!a || a.type !== 'node') return;
    const g = $('vis').querySelector(`.pl-node[data-node="${CSS.escape(a.diagram + '|' + a.id)}"]:not([data-dup])`); if (!g) return;
    const bb = g.getBBox(), cx = bb.x + bb.width - 4, cy = bb.y + bb.height, s = svgScale(g.ownerSVGElement);
    mark(g, 'notemark', `<circle cx="${cx}" cy="${cy}" r="${9 * Math.min(s, 1.6)}"/><text x="${cx}" y="${cy}" text-anchor="middle" dominant-baseline="central" style="font-size:${10 * Math.min(s, 1.6)}px">✎${i + 1}</text>`);
  });
}
async function drawPic(gen) {
  let mm;
  try { mm = await loadMermaid(); }
  catch (e) { for (const c of $$('#vis .canvas')) c.innerHTML = `<div class="err">${esc(e.message)}. The cards, pins and notes still work; the diagrams need it.</div>`; return; }
  if (gen !== picGen) return;
  mm.initialize({startOnLoad: false, securityLevel: 'strict', theme: matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'neutral',
    fontFamily: getComputedStyle(document.body).fontFamily, sequence: {useMaxWidth: true}, flowchart: {useMaxWidth: true, htmlLabels: true}});
  const drawn = [];
  for (let i = 0; i < PIC.dg.length; i++) {
    const {key, d} = PIC.dg[i], el = $('pdg-' + i);
    if (!el) continue;
    try {
      // Only 30 s is short of height; Deep lets a tall diagram stay tall.
      const svg = await drawReadable(mm, el, `pmmd-${gen}-${i}`, withGhosts(key, d), S.tab === 'glance' && (key === 'before' || key === 'after'));
      if (gen !== picGen) return;
      drawn.push([el, svg, key, d]);
    } catch (e) {
      if (gen !== picGen) return;
      el.innerHTML = `<div class="err">This diagram did not draw: ${esc(String(e.message || e).split('\n')[0])}</div>`;
      document.getElementById('dpmmd-' + gen + '-' + i)?.remove();
    }
  }
  shareArch();
  const pair = drawn.filter(x => x[2] === 'before' || x[2] === 'after');
  if (pair.length === 2) sameScale(pair);
  for (const [el, svg, key, d] of drawn) { if (!pair.includes(drawn.find(x => x[0] === el)) || pair.length !== 2) keepReadable(el, svg); attach(svg, key, d); }
  markNotes();
  saveThumb(mm);
}

// Notes on the picture: on a node, a pin or a question. The quote is what the
// note is about in words (a node's label, a pin's label, the question), so
// the agent reads it as it reads a note on the text; the anchor says where.
function placePop(rect) {
  const pop = $('pop'), wrap = $('docw').getBoundingClientRect();
  pop.hidden = false;
  pop.style.left = Math.min(Math.max(8, rect.left - wrap.left), wrap.width - pop.offsetWidth - 16) + 'px';
  pop.style.top = (rect.bottom - wrap.top + $('docw').scrollTop + 8) + 'px';
}
function openPicPop(info, quote, anchor, rect) {
  S.range = null; S.quote = quote; S.anchor = anchor; setKind('comment');
  $('pinfo').innerHTML = info;
  $('pop').classList.toggle('ro', !editable());
  $('pquote').textContent = editable() ? 'Your note goes to the agent with the others' : '';
  $('ptext').value = '';
  placePop(rect);
  if (editable()) $('ptext').focus({preventScroll: true});
}
function openNodePop(g) {
  const [key, id] = g.dataset.node.split('|'), entry = PIC.dg.find(x => x.key === key); if (!entry) return;
  const d = entry.d, nodes = mermaidNodes(d.mermaid), label = nodes.get(id) || id, cls = nodeClass(d.mermaid, id);
  const pins = pinsOf(PIC.spec).filter(p => p.at === key && p.node && findNode(nodes, p.node) === id);
  const refs = [].concat(byNode(d.code, nodes, id) || []).map(refLink);
  const note = byNode(d.notes, nodes, id);
  $$('#vis .pl-node.sel').forEach(x => x.classList.remove('sel')); g.classList.add('sel');
  openPicPop(`<h5>${esc(label)}${['added', 'changed', 'removed'].includes(cls) ? `<span class="st ${cls}">${cls === 'added' ? 'new' : cls}</span>` : ''}</h5>
    <p>${esc(diagramTitle(key, d))}${note ? ' · ' + inline(String(note)) : ''}</p>
    ${pins.length ? `<ul class="plist">${pins.map(p => `<li class="${pinClass(p)}">${pinBadge(p)}<div><b>${inline(p.label || '')}</b><span class="k">${esc(pinKind(p))}</span></div></li>`).join('')}</ul>` : ''}
    ${refs.length ? `<div class="refs touch">${refs.map(l => `<button class="${l.isNew ? 'added' : 'changed'}" data-copy="${esc(l.text)}"><small>${l.isNew ? 'new' : 'code'}</small>${esc(l.text)}${l.name ? ' · ' + esc(l.name) : ''}</button>`).join('')}</div>` : ''}`,
    label, {type: 'node', diagram: key, id, label}, g.getBoundingClientRect());
}
function openPinPop(key, rect) {
  const p = pinsOf(PIC.spec).find(x => pinKey(x) === key); if (!p) return;
  if (p.kind === 'question') { const input = $('vis').querySelector(`input[data-q="${CSS.escape(key)}"]`); if (input) { input.scrollIntoView({block: 'center', behavior: 'smooth'}); input.focus({preventScroll: true}); return; } }
  openPicPop(`<h5>${pinBadge(p)} ${inline(p.label || '')}</h5><p><span class="k" style="color:var(--pc)">${esc(pinKind(p))}</span>${p.node ? ` · on ${esc(p.node)}` : ''}</p><p>${inline(p.text || '')}</p>`,
    p.label || key, {type: 'pin', pin: key, label: p.label || ''}, rect);
}
function answerQuestion(key, text) {
  const p = pinsOf(PIC.spec).find(x => pinKey(x) === key); if (!p) return;
  setAnswer(questionQuote(p), text, {type: 'question', pin: key, ...(Number.isInteger(p.ask) ? {ask: p.ask} : {}), label: p.label || ''});
  for (const b of $('vis').querySelectorAll(`.qc[data-pin="${CSS.escape(key)}"] [data-opt]`)) b.setAttribute('aria-pressed', String(!!text && norm(text).startsWith(norm(b.dataset.opt))));
}
function showAnchor(a) {
  const deep = a.type === 'node' ? a.diagram.startsWith('step:') : !PIC || !PIC.shown30.has(a.pin);
  const go = () => {
    const el = a.type === 'node' ? $('vis').querySelector(`.pl-node[data-node="${CSS.escape(a.diagram + '|' + a.id)}"]`) : $('vis').querySelector(`[data-pin="${CSS.escape(a.pin)}"]`);
    if (!el) return;
    el.scrollIntoView({block: 'center', behavior: 'smooth'});
    if (a.type === 'node') { el.classList.add('sel'); setTimeout(() => el.classList.remove('sel'), 1600); }
  };
  if (S.tab === 'text' || (deep && S.tab === 'glance')) { setTab(deep ? 'deep' : 'glance'); setTimeout(go, 700); } else go();
}
function setTab(t) {
  S.tab = t; store.set('tab', t); closePop(); renderTabs(); renderDoc();
}
function renderTabs() {
  const tabs = $('tabs'); tabs.hidden = !hasPic();
  tabs.innerHTML = [['glance', '30 s'], ['deep', 'Deep'], ['text', 'Text']].map(([k, l]) => `<button data-tab="${k}" aria-pressed="${S.tab === k}" title="${k === 'text' ? 'The plan as written' : k === 'deep' ? 'Every step and pin' : 'The goal, the picture, your questions'}">${l}</button>`).join('');
}

// An earlier note, checked against the picture now shown: by its anchor when
// it has one and both versions have a picture.
function checkAnchored(n) {
  const a = n.anchor, diff = verOf(S.v).diff;
  if (!a || !diff || !verOf(S.v).spec) return '';
  if (a.type === 'node') {
    const r = (diff.diagrams || {})[a.diagram] || {}, lab = norm(a.label);
    const gone = (r.removed || []).some(x => x.id === a.id || norm(x.label) === lab) || r.dropped;
    const changed = (r.changed || []).some(l => norm(l) === lab) || Object.values(r.renamed || {}).some(l => norm(l) === lab);
    if (n.kind === 'remove') return gone ? '<div class="res ok">✓ Removed from the picture</div>' : '<div class="res chk">● Still in the picture. Check it.</div>';
    return gone ? '<div class="res ok">✓ The node is gone from the picture</div>' : changed ? '<div class="res ok">✓ The node changed</div>' : '<div class="res chk">● The node is unchanged. Check it.</div>';
  }
  const r = (diff.pins || {})[a.pin];
  if (a.type === 'question' || n.kind === 'answer') return r === 'answered' ? '<div class="res ok">✓ Became a decision</div>' : r === 'dropped' ? '<div class="res ok">✓ The question is gone</div>' : '';
  if (n.kind === 'remove') return r === 'dropped' ? '<div class="res ok">✓ Pin removed</div>' : '<div class="res chk">● The pin is still there. Check it.</div>';
  return r ? `<div class="res ok">✓ The pin changed (${esc(r)})</div>` : '<div class="res chk">● The pin is unchanged. Check it.</div>';
}
function earlierChecks() {
  const before = S.v > 1 ? reviewOf(S.v - 1) : null;
  if (!before || !before.notes.length) return null;
  const tmp = document.createElement('div'); tmp.innerHTML = md(verOf(S.v).text);
  const text = norm(tmp.textContent), res = before.notes.map(n => checkAnchored(n) || checkNote(n, text));
  return {res, n: before.notes.length, ok: res.filter(c => c.includes('res ok')).length, chk: res.filter(c => c.includes('res chk')).length};
}

/* ------------------------------------------------------------- wiring */

function render() { renderTop(); renderTabs(); renderDoc(); renderSide(); }
async function refresh(force) {
  let next;
  try { const r = await fetch(`/api/plans/${P.label}`, {cache: 'no-store'}); if (!r.ok) return; next = await r.json(); } catch { return; }
  const newer = next.versions.length > P.versions.length, changed = force || newer || next.reviews.length !== P.reviews.length || next.gate !== P.gate || next.hook !== P.hook;
  if (!changed) return;
  const follow = S.v === P.versions.length;
  P = next;
  if (newer) { if (follow) { S.v = latest(); S.view = 'doc'; } loadDraft(); toast(`v${latest()} arrived`); }
  if ($('pop').hidden) render(); else { renderTop(); renderSide(); }
}

$('sidet').addEventListener('click', () => setSide(!S.side));
$('vers').addEventListener('click', e => { const b = e.target.closest('[data-v]'); if (!b) return; S.v = +b.dataset.v; S.view = 'doc'; closePop(); render(); });
$('dbar').addEventListener('click', e => {
  if (!e.target.closest('#dtoggle')) return;
  if (showsPic()) { S.view = 'diff'; setTab('text'); renderSide(); return; }
  S.view = S.view === 'diff' ? 'doc' : 'diff'; closePop(); renderDoc(); renderSide();
});
$('tabs').addEventListener('click', e => { const b = e.target.closest('button[data-tab]'); if (b) { S.view = 'doc'; setTab(b.dataset.tab); renderSide(); } });
$('vis').addEventListener('click', async e => {
  const t = e.target;
  const tab = t.closest('button[data-tab]'); if (tab) { setTab(tab.dataset.tab); return; }
  const enl = t.closest('[data-enlarge]'); if (enl) { enlarge(+enl.dataset.enlarge); return; }
  if (t.closest('#totext')) { S.view = 'diff'; setTab('text'); renderSide(); return; }
  const sec = t.closest('[data-section]');
  if (sec) { S.view = 'doc'; setTab('text'); const h = [...$('doc').querySelectorAll('h1,h2,h3,h4,h5,h6')].find(x => norm(x.textContent) === norm(sec.dataset.section)); if (h) h.scrollIntoView({block: 'start'}); return; }
  const copy = t.closest('[data-copy]');
  if (copy) { toast((await copyText(copy.dataset.copy)) ? `Copied <code>${esc(copy.dataset.copy)}</code>` : esc(copy.dataset.copy)); return; }
  const opt = t.closest('[data-opt]');
  if (opt) { if (!editable()) return; const card = opt.closest('[data-pin]'), input = card.querySelector('input'); input.value = opt.dataset.opt; answerQuestion(card.dataset.pin, input.value); input.focus(); return; }
  if (t.closest('input')) return;
  const node = t.closest('.pl-node');
  const pin = t.closest('[data-pin]');
  if (pin && (t.closest('.pinmark') || t.closest('.plist li') || t.closest('.qh') || t.closest('.pn'))) { openPinPop(pin.dataset.pin, pin.getBoundingClientRect()); return; }
  if (node && !node.dataset.node.includes('|ghost_')) { openNodePop(node); return; }
});
$('vis').addEventListener('input', e => { const q = e.target.dataset && e.target.dataset.q; if (q) answerQuestion(q, e.target.value); });
$('doc').addEventListener('mouseup', () => setTimeout(() => { const sel = selectionInDoc(); if (sel) openPop(sel); }, 0));
$('pk-comment').addEventListener('click', () => { setKind('comment'); $('ptext').focus(); });
$('pk-remove').addEventListener('click', () => { setKind('remove'); $('ptext').focus(); });
$('psave').addEventListener('click', savePop);
$('pcancel').addEventListener('click', closePop);
$('ptext').addEventListener('keydown', e => {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); savePop(); }
  else if (e.key === 'Escape') { e.preventDefault(); closePop(); }
});
$('notes').addEventListener('click', e => {
  const del = e.target.closest('[data-del]');
  if (del) { S.draft.splice(+del.dataset.del, 1); saveDraft(); renderSide(); renderDoc(); return; }
  const n = e.target.closest('.note');
  if (n && n.dataset.anchor) { try { showAnchor(JSON.parse(n.dataset.anchor)); } catch {} return; }
  if (n && S.view === 'doc') { const r = rangeOf($('doc'), n.dataset.quote); if (r) { const top = r.getBoundingClientRect().top - $('docw').getBoundingClientRect().top; $('docw').scrollBy({top: top - 120, behavior: 'smooth'}); } }
});
$('decide').addEventListener('click', e => {
  if (e.target.closest('#approve')) decide('approved');
  else if (e.target.closest('#changes')) decide('changes');
  else if (e.target.closest('#gate')) setGate(!P.gate);
  else { const b = e.target.closest('[data-v]'); if (b) { S.v = +b.dataset.v; S.view = 'doc'; render(); } }
});
$('decide').addEventListener('input', e => {
  if (e.target.id !== 'overall') return;
  saveDraft();
  const n = S.draft.length + (e.target.value.trim() ? 1 : 0), b = $('changes');
  if (b) b.disabled = !n;
  const way = P.hook ? 'as the answer to ExitPlanMode' : `to ${P.agent === 'claude' ? 'Claude' : P.agent || 'the agent'} as a new turn`;
  $('dhint').textContent = n ? `Sends ${n} note${n === 1 ? '' : 's'} ${way}` : 'Request changes needs a note';
});
addEventListener('keydown', e => {
  if (e.key === 'Escape' && $('enlarge') && !$('enlarge').hidden) $('enlarge').hidden = true;
  else if (e.key === 'Escape' && !$('pop').hidden) closePop();
  else if (e.key === 'n' && !e.target.closest('input, textarea') && !e.metaKey && !e.ctrlKey) setSide(!S.side);
  else if (e.key === 'z' && hasPic() && !e.target.closest('input, textarea') && !e.metaKey && !e.ctrlKey) setTab(S.tab === 'glance' ? 'deep' : 'glance');
});

if (P) { loadDraft(); render(); setInterval(() => { if (!document.hidden) refresh(); }, 3000); }
else document.body.innerHTML = '<p style="padding:40px;color:var(--faint)">No such plan.</p>';
</script>
</body>
</html>
"""


if __name__ == "__main__":
    sys.exit(main())
