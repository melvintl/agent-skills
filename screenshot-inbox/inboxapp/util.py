"""Helpers the Screenshot Inbox shares between its modules: settings, the
page files, naming and time, atomic writes, git and HTTP errors."""

from __future__ import annotations

import json
import os
import re
import secrets
import socket
import subprocess
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_DIR = "/tmp/screenshot-inbox"
DEFAULT_PORT = 8877
ID_RE = re.compile(r"[0-9a-f]{12}")
MAX_FIELD = 8000
# The inbox page (served at /) and a plan's review page (/plan/P<n>), each an
# .html file that loads its .css and .js from /web/<name>. Read on every
# request, so an edit shows on reload without restarting the viewer.
WEB = Path(__file__).resolve().parent.parent / "web"
PAGES = ("inbox", "plan")
# The files /web/<name> serves, and their types.
WEB_FILES = {f"{page}.{ext}": ctype for page in PAGES
             for ext, ctype in (("css", "text/css; charset=utf-8"), ("js", "text/javascript; charset=utf-8"))}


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


# ------------------------------------------------------------------ naming


def new_id() -> str:
    return secrets.token_hex(6)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def epoch_ms(iso: str) -> int:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000)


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


def detect_agent() -> str:
    return "claude" if os.environ.get("CLAUDECODE") else ""


# ------------------------------------------------------------------ server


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


# ---------------------------------------------------------------- markdown


def _quote(text: str) -> list[str]:
    return [f"> {line}" if line else ">" for line in text.strip().splitlines()] or ["> (no note)"]
