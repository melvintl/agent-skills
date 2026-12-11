#!/usr/bin/env python3
"""whiteboard: turn a git diff into a diagram-led review page with two zoom levels.

  wb.py collect [--base REF] [--head REF | --worktree] [--repo DIR] [--out DIR]
      Parse the diff into addressable hunks, map each hunk to the symbols it
      touches, and use difftastic (structural, tree-sitter based) to flag hunks
      with no detected structural change. Writes <out>/hunks.json and prints a
      compact listing for the agent to plan the walkthrough from.

  wb.py render [--out DIR] [--no-open] [--check] [--shot]
      Validate <out>/spec.json against hunks.json (every hunk must be explained,
      in a chapter or a bulk group, or flagged as noise; every reference must
      exist; every line ref must hold a changed line; every text field must
      fit its word budget; the 30-second tier keeps to its limit; no fact is
      written twice), slice each node's and pin's lines from the diff into key
      spots, compute the change map, then write index.html and
      pr-description.md and open the page. --check
      loads the page in headless Chromium and reports diagram/link errors;
      --shot also saves screenshot.png (30 s) and screenshot-deep.png.

Stdlib only. difftastic (`difft`) is optional but strongly recommended.
"""

import argparse
import codecs
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CACHE = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "whiteboard"

# Git's built-in hunk-header drivers, enabled without touching the repo.
ATTRIBUTES = """\
*.py diff=python
*.rb diff=ruby
*.go diff=golang
*.rs diff=rust
*.java diff=java
*.kt diff=kotlin
*.cs diff=csharp
*.c diff=cpp
*.h diff=cpp
*.cc diff=cpp
*.cpp diff=cpp
*.hpp diff=cpp
*.php diff=php
*.ex diff=elixir
*.exs diff=elixir
*.md diff=markdown
*.css diff=css
*.html diff=html
*.sh diff=bash
"""

# Definition lines across common languages; group "name" is the symbol.
DEF_PATTERNS = [
    r"(?:async\s+)?def\s+(?P<name>\w+)",
    r"class\s+(?P<name>\w+)",
    r"(?:export\s+)?(?:default\s+)?(?:async\s+)?function\*?\s+(?P<name>\w+)",
    r"(?:export\s+)?(?:abstract\s+)?class\s+(?P<name>\w+)",
    r"(?:export\s+)?(?:interface|type|enum)\s+(?P<name>\w+)",
    r"(?:export\s+)?(?:const|let|var)\s+(?P<name>\w+)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:\([^)]*\)|\w+)\s*(?::[^=]+)?=>",
    r"func\s+(?:\([^)]*\)\s*)?(?P<name>\w+)",
    r"type\s+(?P<name>\w+)\s+(?:struct|interface)",
    r"(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+(?P<name>\w+)",
    r"(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|mod)\s+(?P<name>\w+)",
    r"impl(?:<[^>]*>)?\s+(?:[\w:<>]+\s+for\s+)?(?P<name>[\w:]+)",
    r"(?:(?:public|private|protected|internal|static|final|override|abstract|virtual|suspend)\s+)+[\w<>\[\],.?\s]*?\b(?P<name>\w+)\s*\([^;]*$",
    r"(?:fun|module)\s+(?P<name>[\w.]+)",
]
DEF_RE = re.compile(r"^(?P<indent>\s*)(?:" + "|".join(
    f"(?:{pat.replace('(?P<name>', f'(?P<n{i}>')})" for i, pat in enumerate(DEF_PATTERNS)) + ")")
NOT_SYMBOLS = {"if", "for", "while", "switch", "catch", "return", "new", "else", "elif"}


def run(cmd, cwd=None, env=None, check=True):
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True,
                       errors="replace")
    if check and r.returncode != 0:
        sys.exit(f"wb: {' '.join(cmd)} failed:\n{r.stderr}")
    return r.stdout


def git(repo, *args, check=True):
    return run(["git", "-C", str(repo), *args], check=check)


# ---------------------------------------------------------------- diff parsing

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$")


def decode_path(path):
    """Decode Git's C-quoted UTF-8 paths (including octal byte escapes)."""
    if path.startswith('"') and path.endswith('"'):
        return codecs.escape_decode(path[1:-1].encode("utf-8"))[0].decode("utf-8", errors="replace")
    return path


def parse_diff(text):
    files, f, h = [], None, None
    for line in text.splitlines():
        if line.startswith("diff --git "):
            m = re.match(r'diff --git ("(?:\\.|[^"\\])*"|a/.*?) ("(?:\\.|[^"\\])*"|b/.*)$', line)
            if not m:
                sys.exit(f"wb: could not parse diff paths: {line}")
            old_token, new_token = m.groups()
            # An unquoted path can itself contain " b/". For same-path
            # changes the two equal halves identify the actual separator.
            tokens = line.removeprefix("diff --git ")
            mid = (len(tokens) - 1) // 2
            if (tokens.startswith("a/") and tokens[mid:mid + 1] == " "
                    and tokens[mid + 1:] == "b/" + tokens[2:mid]):
                old_token, new_token = tokens[:mid], tokens[mid + 1:]
            f = {"old": decode_path(old_token).removeprefix("a/"),
                 "new": decode_path(new_token).removeprefix("b/"),
                 "status": "modified", "binary": False, "metadata": [], "hunks": []}
            files.append(f)
            h = None
            continue
        if f is None:
            continue
        if h is None or line[:1] not in (" ", "+", "-", "\\"):
            if line.startswith(("old mode ", "new mode ", "new file mode ", "deleted file mode ",
                                "rename from ", "rename to ", "similarity index ", "Binary files ")):
                f["metadata"].append(line)
            if line.startswith("new file mode"):
                f["status"] = "added"
            elif line.startswith("deleted file mode"):
                f["status"] = "deleted"
            elif line.startswith("rename from "):
                f["status"] = "renamed"
                f["old"] = decode_path(line.removeprefix("rename from "))
            elif line.startswith("rename to "):
                f["new"] = decode_path(line.removeprefix("rename to "))
            elif line.startswith("Binary files"):
                f["binary"] = True
            elif line.startswith("--- ") and line[4:] != "/dev/null":
                f["old"] = decode_path(line[4:].split("\t", 1)[0]).removeprefix("a/")
            elif line.startswith("+++ ") and line[4:] != "/dev/null":
                f["new"] = decode_path(line[4:].split("\t", 1)[0]).removeprefix("b/")
            m = HUNK_RE.match(line)
            if m:
                h = {"old_start": int(m.group(1)), "old_len": int(m.group(2) or 1),
                     "new_start": int(m.group(3)), "new_len": int(m.group(4) or 1),
                     "context": m.group(5).strip(), "lines": []}
                f["hunks"].append(h)
            continue
        h["lines"].append(line)
    return files


SPLIT_MIN = 40  # hunks with more changed lines than this get split per definition


def split_hunk(h, new_owner):
    """Split a large hunk where a new top-level definition starts, so each
    function/test/class is separately addressable. Each piece is a valid hunk."""
    if sum(1 for l in h["lines"] if l[:1] in "+-") <= SPLIT_MIN:
        return [h]
    cuts, n = [], h["new_start"]
    lines = h["lines"]
    for i, line in enumerate(lines):
        tag = line[:1]
        if tag in (" ", "+"):
            owner = new_owner[n - 1] if 0 < n <= len(new_owner) else None
            prev = new_owner[n - 2] if 1 < n <= len(new_owner) + 1 else None
            body = line[1:]
            is_def = DEF_RE.match(body) and owner and "." not in owner and owner != prev
            if is_def and i > 0:
                # Move the cut above a (possibly multi-line) decorator block:
                # the contiguous non-blank lines above the def, if the topmost
                # one is a decorator at the def's indentation.
                j, indent = i, len(body) - len(body.lstrip())
                while j > 0 and lines[j - 1][:1] != "-" and lines[j - 1][1:].strip():
                    j -= 1
                top = lines[j][1:] if j < i else ""
                if j < i and top.lstrip().startswith("@") and len(top) - len(top.lstrip()) == indent:
                    cuts.append(j)
                else:
                    cuts.append(i)
            n += 1
    cuts = sorted({c for c in cuts if c > 0})
    if not cuts:
        return [h]
    pieces, o, n, start = [], h["old_start"], h["new_start"], 0
    for end in cuts + [len(lines)]:
        seg = lines[start:end]
        o_len = sum(1 for l in seg if l[:1] in " -")
        n_len = sum(1 for l in seg if l[:1] in " +")
        if any(l[:1] in "+-" for l in seg):
            pieces.append({"old_start": o if o_len else max(o - 1, 0), "old_len": o_len,
                           "new_start": n if n_len else max(n - 1, 0), "new_len": n_len,
                           "context": h["context"], "lines": seg})
        o += o_len; n += n_len; start = end
    return pieces


def prune_nested(symbols):
    """Drop symbols nested inside one that is itself newly added/removed."""
    whole = {s["name"] for s in symbols if s["kind"] != "modified"}
    return [s for s in symbols
            if not any(s["name"].startswith(w + ".") for w in whole)]


def hunk_changes(h):
    """Line numbers (1-based) of removed old lines and added new lines."""
    o, n, old, new = h["old_start"], h["new_start"], [], []
    for line in h["lines"]:
        tag = line[:1]
        if tag == " ":
            o += 1; n += 1
        elif tag == "-":
            old.append(o); o += 1
        elif tag == "+":
            new.append(n); n += 1
    return old, new


# ------------------------------------------------------------- symbol mapping

def symbol_table(lines):
    """For each line index, the qualified name of its innermost definition."""
    owner, stack = [None] * len(lines), []  # stack of (indent, name)
    for i, line in enumerate(lines):
        if not line.strip():
            owner[i] = stack[-1][1] if stack else None
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        closes_only = stripped in ("}", "};", "})", "end", ")")
        while stack and (indent < stack[-1][0] or (indent == stack[-1][0] and not closes_only)):
            stack.pop()
        m = DEF_RE.match(line)
        name = next((v for k, v in m.groupdict().items() if k != "indent" and v), None) if m else None
        if name and name not in NOT_SYMBOLS:
            qual = f"{stack[-1][1]}.{name}" if stack else name
            stack.append((indent, qual))
        owner[i] = stack[-1][1] if stack else None
    return owner


def symbols_for(owner, line_numbers):
    return {owner[n - 1] or "(top level)" for n in line_numbers if 0 < n <= len(owner)}


# -------------------------------------------------------- difftastic analysis

def difft_semantic_lines(old_text, new_text, name):
    """Return (old_lines, new_lines, language) that difftastic considers changed,
    or None if difft is unavailable / failed."""
    if not shutil.which("difft"):
        return None
    with tempfile.TemporaryDirectory() as d:
        a, b = Path(d, "a"), Path(d, "b")
        a.mkdir(); b.mkdir()
        (a / name).write_text(old_text)
        (b / name).write_text(new_text)
        env = {**os.environ, "DFT_UNSTABLE": "yes", "DFT_DISPLAY": "json", "DFT_COLOR": "never"}
        try:
            r = subprocess.run(["difft", str(a / name), str(b / name)], env=env,
                               capture_output=True, text=True, timeout=60)
            data = json.loads(r.stdout)
        except Exception:
            return None
    old, new = set(), set()
    for chunk in data.get("chunks", []):
        for entry in chunk:
            if entry.get("lhs"):
                old.add(entry["lhs"]["line_number"] + 1)
            if entry.get("rhs"):
                new.add(entry["rhs"]["line_number"] + 1)
    return old, new, data.get("language")


# -------------------------------------------------------------------- collect

def default_base(repo):
    for ref in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        if git(repo, "rev-parse", "--verify", "-q", ref, check=False).strip():
            return ref
    sys.exit("wb: could not guess a base branch; pass --base")


def slug(s):
    return re.sub(r"[^\w.-]+", "-", s).strip("-") or "head"


def cmd_collect(a):
    repo = Path(git(a.repo, "rev-parse", "--show-toplevel").strip())
    base = a.base or default_base(repo)
    head = "WORKTREE" if a.worktree else (a.head or "HEAD")
    mb = git(repo, "merge-base", base, "HEAD" if a.worktree else head).strip()
    head_label = head if a.worktree else git(repo, "rev-parse", "--abbrev-ref", head, check=False).strip()
    if head_label in ("HEAD", ""):
        head_label = git(repo, "rev-parse", "--short", head).strip()
    out = Path(a.out).resolve() if a.out else CACHE / repo.name / slug(head_label + ("-wt" if a.worktree else ""))
    out.mkdir(parents=True, exist_ok=True)

    with tempfile.NamedTemporaryFile("w", suffix=".gitattributes", delete=False) as af:
        af.write(ATTRIBUTES)
    diff_args = ["-c", f"core.attributesFile={af.name}", "diff", "-M", "--no-color",
                 "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/", "-U3", mb] + ([] if a.worktree else [head])
    text = git(repo, *diff_args)
    if a.worktree:  # include untracked files
        for path in git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
            if not path or (repo / path).resolve().is_relative_to(out):
                continue
            text += "\n" + run(["git", "-C", str(repo), "diff", "--no-index", "--no-color",
                                "--src-prefix=a/", "--dst-prefix=b/", "/dev/null", path], check=False)
    os.unlink(af.name)

    def read(rev, path):
        if rev == "WORKTREE":
            p = repo / path
            return p.read_text(errors="replace") if p.is_file() else ""
        return git(repo, "show", f"{rev}:{path}", check=False)

    files_out, hunks_out = [], []
    for f in parse_diff(text):
        path = f["new"] if f["status"] != "deleted" else f["old"]
        old_text = "" if f["status"] == "added" else read(mb, f["old"])
        new_text = "" if f["status"] == "deleted" else read(head, f["new"])
        old_owner = symbol_table(old_text.splitlines())
        new_owner = symbol_table(new_text.splitlines())
        old_defs, new_defs = set(filter(None, old_owner)), set(filter(None, new_owner))
        sem = None
        if f["status"] in ("modified", "renamed") and not f["binary"]:
            sem = difft_semantic_lines(old_text, new_text, Path(path).name)
        language = sem[2] if sem else None
        file_hunks = []
        pieces = [x for h in f["hunks"] for x in split_hunk(h, new_owner)]
        for i, h in enumerate(pieces, 1):
            old_ch, new_ch = hunk_changes(h)
            touched = symbols_for(old_owner, old_ch) | symbols_for(new_owner, new_ch)
            symbols = []
            for s in sorted(touched):
                kind = "modified"
                if s != "(top level)":
                    if s in new_defs and s not in old_defs:
                        kind = "added"
                    elif s in old_defs and s not in new_defs:
                        kind = "removed"
                symbols.append({"name": s, "kind": kind})
            symbols = prune_nested(symbols)
            if len(symbols) > 1:
                symbols = [s for s in symbols if s["name"] != "(top level)"]
            noise = bool(sem) and not (set(old_ch) & sem[0]) and not (set(new_ch) & sem[1])
            hid = f"{path}#{i}"
            hunk = {
                "id": hid, "file": path, "index": i,
                "old_path": f["old"], "new_path": f["new"],
                "header": f"@@ -{h['old_start']},{h['old_len']} +{h['new_start']},{h['new_len']} @@ {h['context']}".rstrip(),
                "new_start": h["new_start"], "old_start": h["old_start"],
                "added": len(new_ch), "removed": len(old_ch),
                "symbols": symbols, "noise": noise,
                "patch": "\n".join(h["lines"]),
            }
            file_hunks.append(hunk)
        # Metadata must participate in coverage, even when Git emits no text hunks.
        if not file_hunks or f["status"] == "renamed" or any(
                line.startswith(("old mode ", "new mode ")) for line in f["metadata"]):
            index = len(file_hunks) + 1
            change = "\n".join(f["metadata"]) or f"{f['status']}: {path} (no textual patch)"
            file_hunks.append({
                "id": f"{path}#{index}", "file": path, "index": index,
                "old_path": f["old"], "new_path": f["new"], "type": "metadata",
                "change": change, "header": "", "patch": "",
                "new_start": 0, "old_start": 0, "added": 0, "removed": 0,
                "symbols": [], "noise": False,
            })
        hunks_out += file_hunks
        files_out.append({
            "path": path, "old_path": f["old"], "status": f["status"], "binary": f["binary"],
            "language": language, "difftastic": sem is not None,
            "added": sum(h["added"] for h in file_hunks),
            "removed": sum(h["removed"] for h in file_hunks),
            "hunks": [h["id"] for h in file_hunks],
        })

    meta = {
        "repo": str(repo), "repo_name": repo.name, "base": base, "merge_base": mb,
        "head": head_label, "worktree": a.worktree,
        "head_sha": None if a.worktree else git(repo, "rev-parse", head).strip(),
        "commits": [] if a.worktree else git(repo, "log", "--format=%h %s", f"{mb}..{head}").splitlines(),
        "difftastic": bool(shutil.which("difft")),
    }
    (out / "hunks.json").write_text(json.dumps({"meta": meta, "files": files_out, "hunks": hunks_out}, indent=1))

    # Compact listing for the agent.
    total_a = sum(f["added"] for f in files_out)
    total_r = sum(f["removed"] for f in files_out)
    print(f"out: {out}")
    print(f"diff: {base} ({mb[:9]}) .. {head_label}   files={len(files_out)} hunks={len(hunks_out)} +{total_a} -{total_r}")
    if not meta["difftastic"]:
        print("note: difft not found, formatting-noise detection disabled")
    for c in meta["commits"][:30]:
        print(f"commit: {c}")
    for f in files_out:
        print(f"\n{f['path']}  [{f['status']}{', ' + f['language'] if f['language'] else ''}]  +{f['added']} -{f['removed']}")
        for hid in f["hunks"]:
            h = next(x for x in hunks_out if x["id"] == hid)
            syms = ", ".join(f"{s['name']}{'' if s['kind'] == 'modified' else ' (' + s['kind'] + ')'}" for s in h["symbols"])
            marker = "METADATA " if h.get("type") == "metadata" else "NOISE " if h["noise"] else ""
            print(f"  {hid:<40} +{h['added']:<4} -{h['removed']:<4} {marker}{syms}")


# --------------------------------------------------------------------- render

def expand_ref(ref, by_id, by_file):
    if ref in by_id:
        return [ref]
    if ref in by_file:
        return by_file[ref]
    m = re.match(r"^(.*)#(\d+)-(\d+)$", ref, re.S)  # path#2-5
    if m and m.group(1) in by_file:
        start, end = int(m.group(2)), int(m.group(3))
        if start > end or end - start + 1 > len(by_file[m.group(1)]):
            return None
        ids = [f"{m.group(1)}#{i}" for i in range(start, end + 1)]
        return ids if all(r in by_id for r in ids) else None
    return None


# Code a node shows when selected: `path:L18-24` or `path:L18`, numbered as in
# the new file (what the reader's editor shows). render slices it from the diff.
LINES_RE = re.compile(r"^(?P<path>.+):L(?P<a>\d+)(?:-(?P<b>\d+))?$", re.S)
SPOT_HINT = 40  # changed lines; a spot showing more than this isn't an excerpt


def slice_lines(ref, by_id, by_file):
    """`path:L18-24` -> one excerpt per hunk the range touches: the hunk's lines
    inside the range, with the removals that sit between them. Each excerpt is
    a valid hunk of its own. None if the reference is malformed or names no
    changed line."""
    m = LINES_RE.match(ref)
    if not m or m["path"] not in by_file:
        return None
    a = int(m["a"]); b = int(m["b"] or a)
    if a < 1 or b < a:
        return None
    excerpts = []
    for hid in by_file[m["path"]]:
        h = by_id[hid]
        if h.get("type") == "metadata":
            continue
        o, n, kept, first, keep = h["old_start"], h["new_start"], [], None, False
        for line in h["patch"].split("\n"):
            tag = line[:1]
            if tag == "\\":  # "No newline at end of file" follows the line it qualifies
                if keep:
                    kept.append(line)
                continue
            keep = a <= n <= b  # a removal sits just before new line n
            if keep:
                kept.append(line)
                first = first or (o, n)
            if tag in (" ", "-"):
                o += 1
            if tag in (" ", "+"):
                n += 1
        if not any(l[:1] in "+-" for l in kept):
            continue
        old_len = sum(1 for l in kept if l[:1] in " -")
        new_len = sum(1 for l in kept if l[:1] in " +")
        old_start = first[0] if old_len else max(first[0] - 1, 0)
        new_start = first[1] if new_len else max(first[1] - 1, 0)
        last = new_start + max(new_len, 1) - 1
        # Excerpts sit in a narrow dock: drop the indentation every line shares.
        indents = [re.match(r"[ \t]*", l[1:]).group() for l in kept if l[:1] != "\\" and l[1:].strip()]
        cut = len(os.path.commonprefix(indents)) if indents else 0
        kept = [l if l[:1] == "\\" else l[:1] + l[1 + cut:] for l in kept]
        excerpts.append({
            **{k: h[k] for k in ("file", "old_path", "new_path", "symbols", "noise")},
            "id": f"{hid}:L{a}-{b}", "of": hid, "ref": ref, "dedent": cut,
            "lines": f"L{new_start}" + (f"-{last}" if last > new_start else ""),
            "header": f"@@ -{old_start},{old_len} +{new_start},{new_len} @@",
            "old_start": old_start, "new_start": new_start,
            "added": sum(1 for l in kept if l[:1] == "+"), "removed": sum(1 for l in kept if l[:1] == "-"),
            "patch": "\n".join(kept),
        })
    return excerpts or None


def code_refs(value):
    """A node's code or a pin's lines: one line ref or a list of them ([] = deliberately none)."""
    return [value] if isinstance(value, str) else value


def line_refs_ok(value):
    refs = code_refs(value)
    return isinstance(refs, list) and all(isinstance(r, str) and LINES_RE.match(r) for r in refs)


def changed(h):
    return (h.get("added") or 0) + (h.get("removed") or 0)


CODE_TERM = re.compile(r"(?<![`\w])(?:[a-z]+_[a-z_]+|[a-z]+[A-Z]\w*|\w+\(\))(?![`\w])")
JARGON_LIMIT = 5  # code terms per 100 words in visible text

# The page is diagram-led: pictures carry the story, text annotates them.
# Every visible text field has a word budget, and render refuses a spec that
# breaks one. Node notes are click-to-reveal, so they get the roomiest budget.
# Fields shown at 30 seconds (the tagline and the top pins) get tighter ones.
BUDGET = {
    "tagline": 25, "top pin label": 8, "top pin text": 20,
    "verdict.because": 40, "verdict.unverified": 40,
    "chapter title": 12, "caption": 45, "pin label": 8, "pin text": 30,
    "node note": 50, "bulk label": 6, "bulk text": 25, "evidence result": 25,
}
CAPTION_SENTENCES = 2
# Two zoom levels. 30 s shows the verdict, the tagline, the architecture
# picture and its top pins; Deep adds everything else and never restates it.
TIERS = ("30s", "deep")
GLANCE_WORDS = 75  # hard limit: a 30-second view that needs reading has failed
DEEP_WORDS_TARGET = 500  # words Deep adds, excluding node notes and code
MAX_TOP_PINS = 2
SHINGLE = 6  # this many words in a row, found in two fields, is a restated fact
VERDICTS = ("ready to merge", "changes needed", "insufficient evidence")
PIN_KINDS = ("blocker", "risk", "question", "decision")
LEVELS = ("low", "medium", "high")
BASES = ("documented", "inferred", "unknown")
STATUSES = ("passed", "failed", "blocked", "skipped")
RANK = {None: 0, "low": 1, "medium": 2, "high": 3}
MAP_ROLES = ("logic", "tests", "docs", "bulk")  # "bulk" = copied, generated or mechanical
# Keys of the retired prose-first format. Their content now lives in pins,
# node notes and captions; refusing them keeps old habits from creeping back.
RETIRED = {
    "summary": "tagline", "briefing": "architecture (before/after diagrams)",
    "review": "verdict", "overview_diagrams": "architecture",
    "decisions": "decision pins on diagram nodes", "check": "risk pins on diagram nodes",
    "tldr": "tagline, verdict.call and architecture (the 30-second tier)",
    "risks": "risk pins on diagram nodes; mark the top ones \"top\": true",
}
RETIRED_CHAPTER = {
    "narrative": "caption (2 sentences) and node notes", "summary": "caption",
    "review_hints": "pins", "under_the_hood": "node notes", "trace": "a sequenceDiagram",
    "diagrams": "diagram (exactly one)", "risk_note": "pins",
    "card": "title", "detail": "caption and node notes",
}


def words(text):
    text = re.sub(r"\]\(#hunk:[^)]*\)", "]", text or "")  # link targets aren't prose
    return len(re.findall(r"\S+", text))


def sentences(text):
    text = re.sub(r"`[^`]*`|\]\([^)]*\)", "", text or "")
    return len(re.findall(r"[.!?](?=\s|$)", text.strip())) or (1 if text.strip() else 0)


def code_density(text):
    """Code terms (backtick spans and bare identifiers) per 100 words."""
    text = re.sub(r"\]\(#hunk:[^)]*\)", "]", text or "")
    spans = re.findall(r"`[^`]+`", text)
    rest = re.sub(r"`[^`]+`", " ", text)
    count = len(re.findall(r"[A-Za-z']+", rest)) + len(spans)
    return (len(spans) + len(CODE_TERM.findall(rest))) * 100 / max(count, 1), count


def is_text(value):
    return isinstance(value, str) and bool(value.strip())


def spec_diagrams(spec):
    """(where, diagram) pairs in page order: architecture first, then chapters."""
    arch = spec.get("architecture") if isinstance(spec.get("architecture"), dict) else {}
    out = [(f"architecture.{k}", arch[k]) for k in ("before", "after") if isinstance(arch.get(k), dict)]
    for ch in spec.get("chapters") or []:
        if isinstance(ch, dict) and isinstance(ch.get("diagram"), dict):
            out.append((f"chapter {ch.get('id')!r}", ch["diagram"]))
    return out


def visible_fields(spec):
    """(tier, where, budget key, text) for every prose field shown on the page,
    the 30-second tier first."""
    verdict = spec.get("verdict") if isinstance(spec.get("verdict"), dict) else {}
    yield "30s", "tagline", "tagline", spec.get("tagline")
    pins = [(where, i, p) for where, d in spec_diagrams(spec)
            for i, p in enumerate(d.get("pins") or []) if isinstance(p, dict)]
    for where, i, p in pins:
        if p.get("top") is True:
            yield "30s", f"{where} pin {i + 1} label", "top pin label", p.get("label")
            yield "30s", f"{where} pin {i + 1} text", "top pin text", p.get("text")
    yield "deep", "verdict.because", "verdict.because", verdict.get("because")
    yield "deep", "verdict.unverified", "verdict.unverified", verdict.get("unverified")
    for i, e in enumerate(verdict.get("evidence") or []):
        if isinstance(e, dict):
            yield "deep", f"evidence {i + 1} result", "evidence result", e.get("result")
    for i, b in enumerate(spec.get("bulk") or []):
        if isinstance(b, dict):
            yield "deep", f"bulk {i + 1} label", "bulk label", b.get("label")
            yield "deep", f"bulk {i + 1} text", "bulk text", b.get("text")
    for ch in spec.get("chapters") or []:
        if isinstance(ch, dict):
            yield "deep", f"chapter {ch.get('id')!r} title", "chapter title", ch.get("title")
            yield "deep", f"chapter {ch.get('id')!r} caption", "caption", ch.get("caption")
    for where, d in spec_diagrams(spec):
        for label, note in (d.get("notes") or {}).items() if isinstance(d.get("notes"), dict) else ():
            yield "deep", f"{where} note {label!r}", "node note", note
    for where, i, p in pins:
        if p.get("top") is not True:
            yield "deep", f"{where} pin {i + 1} label", "pin label", p.get("label")
            yield "deep", f"{where} pin {i + 1} text", "pin text", p.get("text")


def plain_language_report(spec):
    """Visible fields that read like code."""
    for _, where, _, text in visible_fields(spec):
        if not isinstance(text, str):
            continue
        d, count = code_density(text)
        if count >= 12 and d > JARGON_LIMIT:
            yield where, round(d, 1), count


def word_count(spec):
    """Words each zoom level shows, plus those behind click-to-reveal node notes.
    Deep counts only what it adds to the 30-second view."""
    counts = {"30s": 0, "deep": 0, "notes": 0}
    for tier, _, key, text in visible_fields(spec):
        if isinstance(text, str):
            counts["notes" if key == "node note" else tier] += words(text)
    return counts


def shingles(text):
    text = re.sub(r"\]\(#hunk:[^)]*\)", "]", text)
    tokens = re.findall(r"[a-z0-9']+", text.lower())
    return {" ".join(tokens[i:i + SHINGLE]) for i in range(len(tokens) - SHINGLE + 1)}


def repetition_errors(spec):
    """Each fact is written once. Deep adds to the 30-second view; a pin, note
    or caption that restates another field is refused."""
    seen, errors = {}, []
    for tier, where, _, text in visible_fields(spec):
        if not isinstance(text, str):
            continue
        own = shingles(text)
        clash = next((s for s in sorted(own) if s in seen and seen[s][1] != where), None)
        if clash:
            first_tier, first = seen[clash]
            hint = ("Deep adds to the 30-second view and never restates it"
                    if first_tier != tier else "say it once, where it belongs")
            errors.append(f"repeat: {where} restates {first} (\"{clash} …\"); {hint}")
        for s in own:
            seen.setdefault(s, (tier, where))
    return errors


def top_pin_errors(spec):
    """The 30-second view shows 1-2 top pins on the architecture picture, and
    nothing hidden behind Deep may outrank them."""
    pins = [(where, p) for where, d in spec_diagrams(spec) for p in d.get("pins") or [] if isinstance(p, dict)]
    errors = [f"{where}: \"top\" must be true or absent" for where, p in pins if p.get("top") not in (None, True)]
    top = [(where, p) for where, p in pins if p.get("top") is True]
    if len(top) > MAX_TOP_PINS:
        errors.append(f"{len(top)} top pins; the 30-second view shows at most {MAX_TOP_PINS}")
    for where, p in top:
        if not where.startswith("architecture."):
            errors.append(f"{where}: top pin {p.get('label')!r} must sit on the architecture picture, "
                          "the only diagram shown at 30 seconds; add a node for it there")
    if pins and not top:
        errors.append("mark the 1-2 pins that matter most \"top\": true; they are the 30-second view's only pins")
    elif top:
        worst = min(pin_rank(p) for _, p in top)
        for where, p in pins:
            if p.get("top") is not True and pin_rank(p) < worst:
                errors.append(f"{where}: pin {p.get('label')!r} outranks every top pin; "
                              "the 30-second view must show the most severe pins")
    return errors


def pin_rank(p):
    """Severity order, most severe first; matches the page's PIN_ORDER."""
    key = p.get("level") if p.get("kind") == "risk" else p.get("kind")
    return {"blocker": 0, "high": 1, "medium": 2, "question": 3, "low": 4, "decision": 5}.get(key, 6)


def diagram_errors(where, d):
    errors = []
    if not isinstance(d, dict) or not is_text(d.get("mermaid")):
        return [f"{where}: diagram needs a mermaid source"]
    for key in ("links", "notes"):
        value = d.get(key, {})
        if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
            errors.append(f"{where}: {key} must map node labels to text")
    code = d.get("code", {})
    if not isinstance(code, dict) or not all(isinstance(k, str) and line_refs_ok(v) for k, v in code.items()):
        errors.append(f"{where}: code must map node labels to line refs like \"path:L18-24\" "
                      "(new-file line numbers), or [] for none")
    pins = d.get("pins", [])
    if not isinstance(pins, list):
        return errors + [f"{where}: pins must be a list"]
    for i, p in enumerate(pins):
        at = f"{where} pin {i + 1}"
        if not isinstance(p, dict):
            errors.append(f"{at}: must be an object")
            continue
        if not is_text(p.get("node")):
            errors.append(f"{at}: needs the node label it sits on")
        if p.get("kind") not in PIN_KINDS:
            errors.append(f"{at}: kind must be one of {', '.join(PIN_KINDS)}")
        if p.get("kind") == "risk" and p.get("level") not in LEVELS:
            errors.append(f"{at}: a risk pin needs level low, medium or high")
        if p.get("kind") == "decision" and p.get("basis") not in BASES:
            errors.append(f"{at}: a decision pin needs basis documented, inferred or unknown")
        for key in ("label", "text"):
            if not is_text(p.get(key)):
                errors.append(f"{at}: {key} must be non-empty text")
        if not isinstance(p.get("hunks", []), list) or not all(isinstance(r, str) for r in p.get("hunks", [])):
            errors.append(f"{at}: hunks must be a list of strings")
        if not line_refs_ok(p.get("lines", [])):
            errors.append(f"{at}: lines must be line refs like [\"path:L18-24\"] (new-file line numbers), "
                          "or [] for an area")
    return errors


def spec_errors(spec):
    """Structure and word-budget errors, checked before any reference is resolved."""
    if not isinstance(spec, dict):
        return ["spec must be a JSON object"]
    errors = [f"{k!r} is retired in the diagram-led format; use {v}" for k, v in RETIRED.items() if k in spec]
    for key in ("title", "tagline"):
        if not is_text(spec.get(key)):
            errors.append(f"{key} must be non-empty text")
    if spec.get("risk") not in LEVELS:
        errors.append("risk must be low, medium or high")
    arch = spec.get("architecture")
    if not isinstance(arch, dict) or "after" not in arch:
        errors.append("architecture.after is required: open with a picture of the change, not a paragraph")
    else:
        for k in ("before", "after"):
            if k in arch:
                errors += diagram_errors(f"architecture.{k}", arch[k])
    verdict = spec.get("verdict")
    if not isinstance(verdict, dict):
        errors.append("verdict must be an object")
    else:
        if verdict.get("call") not in VERDICTS:
            errors.append(f"verdict.call must be one of: {', '.join(VERDICTS)}")
        for key in ("because", "unverified"):
            if not is_text(verdict.get(key)):
                errors.append(f"verdict.{key} must be non-empty text")
        evidence = verdict.get("evidence")
        if not isinstance(evidence, list):
            errors.append("verdict.evidence must be a list (empty if no checks attempted)")
            evidence = []
        for e in evidence:
            if (not isinstance(e, dict) or e.get("status") not in STATUSES
                    or not is_text(e.get("command")) or not is_text(e.get("result"))):
                errors.append(f"each evidence entry needs command, status ({'/'.join(STATUSES)}) and result")
    bulk = spec.get("bulk", [])
    if not isinstance(bulk, list):
        errors.append("bulk must be a list")
        bulk = []
    for i, b in enumerate(bulk):
        if (not isinstance(b, dict) or not is_text(b.get("label")) or not is_text(b.get("text"))
                or not isinstance(b.get("hunks"), list) or not b["hunks"]
                or not all(isinstance(r, str) for r in b["hunks"])):
            errors.append(f"bulk {i + 1}: needs label, text and a non-empty hunks list")
        elif b.get("role", "bulk") not in MAP_ROLES:
            errors.append(f"bulk {i + 1}: role must be one of {', '.join(MAP_ROLES)}")
    chapters = spec.get("chapters")
    if not isinstance(chapters, list):
        errors.append("chapters must be a list")
        chapters = []
    for ci, ch in enumerate(chapters):
        at = f"chapter {ci + 1}"
        if not isinstance(ch, dict):
            errors.append(f"{at}: must be an object")
            continue
        errors += [f"{at}: {k!r} is retired; use {v}" for k, v in RETIRED_CHAPTER.items() if k in ch]
        if ch.get("risk") not in LEVELS:
            errors.append(f"{at}: risk must be low, medium or high")
        for key in ("title", "caption"):
            if not is_text(ch.get(key)):
                errors.append(f"{at}: {key} must be non-empty text")
        if "diagram" not in ch:
            errors.append(f"{at}: every chapter needs exactly one diagram")
        else:
            errors += diagram_errors(at, ch["diagram"])
        if not isinstance(ch.get("hunks", []), list) or not all(isinstance(r, str) for r in ch.get("hunks", [])):
            errors.append(f"{at}: hunks must be a list of strings")
        if is_text(ch.get("caption")) and sentences(ch["caption"]) > CAPTION_SENTENCES:
            errors.append(f"{at}: caption has {sentences(ch['caption'])} sentences; "
                          f"keep {CAPTION_SENTENCES} and move the rest into node notes")
    for tier, where, key, text in visible_fields(spec):
        if isinstance(text, str) and words(text) > BUDGET[key]:
            errors.append(f"budget: {where} has {words(text)} words (max {BUDGET[key]} at {tier}); "
                          f"cut it, or move detail into a node note")
    if errors:
        return errors
    glance = word_count(spec)["30s"]
    if glance > GLANCE_WORDS:
        errors.append(f"budget: the 30-second view has {glance} words (max {GLANCE_WORDS}); "
                      "shorten the tagline or the top pins")
    return errors + top_pin_errors(spec) + repetition_errors(spec)


def collect_pins(spec):
    """Number every pin: the top pins first, as the 30-second view shows them,
    then the rest in page order. Pins are the single home of each risk and
    decision; the end-of-page lists only index them."""
    pins = []
    for where, d in spec_diagrams(spec):
        links = {k.strip().lower(): v for k, v in (d.get("links") or {}).items()}
        for p in d.get("pins") or []:
            p["top"] = p.get("top") is True
            p["where"] = where.removeprefix("chapter ").strip("'")
            if not p.get("hunks") and links.get(p["node"].strip().lower()):
                p["hunks"] = [links[p["node"].strip().lower()]]
            pins.append(p)
    pins.sort(key=lambda p: not p["top"])  # stable: page order within each tier
    for i, p in enumerate(pins):
        p["n"] = i + 1
    return pins


def diagram_spots(d):
    """The diagram's key spots: one per node with code or a pin with lines.
    A spot shows its pins' lines first, badged with the pin, then the node's
    own code. Pinned spots lead, most severe first; the rest keep spec order.
    The page opens the first one."""
    key = lambda label: label.strip().lower()
    spots = {}
    for node, ids in (d.get("excerpts") or {}).items():
        spots.setdefault(key(node), {"node": node, "own": ids, "pins": []})
    for p in d.get("pins") or []:
        spots.setdefault(key(p["node"]), {"node": p["node"], "own": [], "pins": []})["pins"].append(p)
    out = []
    for i, s in enumerate(spots.values()):
        pins = sorted(s["pins"], key=pin_rank)
        badged = {}  # excerpt -> the pin whose lines it shows
        for p in pins:
            for x in p.get("excerpts") or []:
                badged.setdefault(x, p["n"])
        ids = list(dict.fromkeys([*badged, *s["own"]]))
        if not ids:
            continue
        out.append({"node": s["node"], "excerpts": ids, "badges": badged, "pins": [p["n"] for p in pins],
                    "rank": pin_rank(pins[0]) if pins else 6, "order": i})
    out.sort(key=lambda s: (s["rank"], s["order"]))
    return out


def code_report(spec, by_id, excerpts):
    """How much code each diagram opens on and holds in its spots, and pins left without any."""
    rows, lines = [], []
    for where, d in spec_diagrams(spec):
        spots = d.get("spots") or []
        size = lambda s: sum(changed(excerpts[x]) for x in s["excerpts"])
        opens = f"opens {size(spots[0])}" if spots else "opens 0"
        held = sum(size(s) for s in spots)
        ch = next((c for c in spec.get("chapters") or [] if c.get("diagram") is d), None)
        if ch is not None:
            rows.append(f"{ch['id']} {len(spots)} spots, {opens}, {held}/{sum(changed(by_id[h]) for h in ch['hunks'])}")
        elif spots:
            rows.append(f"{where.removeprefix('architecture.')} {len(spots)} spots, {opens}, {held}")
        coded = {k.strip().lower() for k in d.get("code") or {}}
        for p in d.get("pins") or []:
            if "lines" not in p and p["node"].strip().lower() not in coded:
                lines.append(f"code: pin {p['n']} {p['label']!r} has no code: its node names none and the pin "
                             "has no \"lines\"; give it \"lines\" (path:L18-24), or [] if it concerns a whole area")
        for s in spots:
            if size(s) > SPOT_HINT:
                lines.append(f"code: {where} node {s['node']!r} shows {size(s)} changed lines; "
                             f"narrow it to the lines that carry the point (max {SPOT_HINT})")
    return ["code: changed lines per diagram (spots, lines the first spot opens on, "
            "lines in all spots/in chapter): " + " · ".join(rows)] + lines


def verdict_errors(spec, pins, unexplained):
    call = spec["verdict"]["call"]
    blockers = [p for p in pins if p["kind"] == "blocker"]
    if call == "ready to merge" and (blockers or unexplained):
        return ["ready to merge is incompatible with blocker pins or unexplained non-noise hunks"]
    if call == "changes needed" and not blockers:
        return ["changes needed requires a blocker pin; use insufficient evidence for uncertainty"]
    return []


# Roles for the change map. Order matters: a lockfile under docs/ is bulk,
# a markdown file under tests/ is docs.
ROLE_PATTERNS = [
    ("bulk", re.compile(r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|Cargo\.lock"
                        r"|poetry\.lock|uv\.lock|Pipfile\.lock|Gemfile\.lock|composer\.lock|go\.sum|flake\.lock)$"
                        r"|\.min\.(js|css)$|\.snap$|_pb2\.py$|\.pb\.go$"
                        r"|(^|/)(vendor|third_party|generated|__generated__)/")),
    ("docs", re.compile(r"\.(md|mdx|rst|adoc|txt)$|(^|/)(LICENSE|NOTICE|CHANGELOG)[^/]*$", re.I)),
    ("tests", re.compile(r"(^|/)(tests?|__tests__|spec|specs)/|(^|/)test_[^/]*$|_test\.\w+$|\.(test|spec)\.\w+$")),
    ("docs", re.compile(r"(^|/)docs?/")),
]


def file_role(path):
    return next((role for role, pat in ROLE_PATTERNS if pat.search(path)), "logic")


def area_of(path):
    parts = path.split("/")[:-1]
    return "/".join(parts[:2]) or "(root)"


def change_map(data, spec, pins, unexplained):
    """Files grouped into areas, sized by changed lines, tagged with role and
    risk. The page lays this out as a treemap."""
    hunks = {h["id"]: h for h in data["hunks"]}
    chapter_of, bulk_of, risk = {}, {}, {}
    for i, ch in enumerate(spec.get("chapters") or []):
        for h in ch["hunks"]:
            chapter_of.setdefault(h, i)
            if RANK[ch.get("risk")] > RANK[risk.get(h)]:
                risk[h] = ch.get("risk")
    for i, b in enumerate(spec.get("bulk") or []):
        for h in b["hunks"]:
            bulk_of.setdefault(h, i)
    for p in pins:
        level = {"blocker": "high", "question": "medium", "risk": p.get("level")}.get(p["kind"])
        for h in p.get("hunks") or []:
            if RANK[level] > RANK[risk.get(h)]:
                risk[h] = level
    areas = {}
    for f in data["files"]:
        ids = [h for h in f["hunks"] if h in hunks]
        groups = {bulk_of.get(h) for h in ids}
        if ids and None not in groups and len(groups) == 1:
            role = spec["bulk"][groups.pop()].get("role", "bulk")
        elif ids and all(hunks[h]["noise"] for h in ids):
            role = "noise"
        else:
            role = file_role(f["path"])
        areas.setdefault(area_of(f["path"]), []).append({
            "path": f["path"], "status": f["status"], "role": role,
            "lines": f["added"] + f["removed"], "added": f["added"], "removed": f["removed"],
            "risk": max((risk.get(h) for h in ids), key=lambda r: RANK[r], default=None),
            "chapters": sorted({chapter_of[h] for h in ids if h in chapter_of}),
            "bulk": sorted({bulk_of[h] for h in ids if h in bulk_of}),
            "unexplained": sum(h in unexplained for h in ids),
            "hunk": ids[0] if ids else None,
        })
    out = [{"name": name, "lines": sum(f["lines"] for f in files),
            "files": sorted(files, key=lambda f: -f["lines"])} for name, files in areas.items()]
    return sorted(out, key=lambda a: -a["lines"])


def cmd_render(a):
    out = Path(a.out).resolve() if a.out else None
    if out is None:
        candidates = sorted(CACHE.glob("*/*/spec.json"), key=lambda p: p.stat().st_mtime)
        if not candidates:
            sys.exit("wb: no spec.json found; pass --out")
        out = candidates[-1].parent
    data = json.loads((out / "hunks.json").read_text())
    try:
        spec = json.loads((out / "spec.json").read_text())
    except json.JSONDecodeError as e:
        sys.exit(f"wb: spec.json is not valid JSON: {e}")

    def fail(errors):
        print("wb: spec errors (fix these and re-run render):", *errors, sep="\n  ", file=sys.stderr)
        sys.exit(1)

    errors = spec_errors(spec)
    if errors:
        fail(errors)

    by_id = {h["id"]: h for h in data["hunks"]}
    by_file = {}
    for h in data["hunks"]:
        by_file.setdefault(h["file"], []).append(h["id"])
    covered, excerpts = set(), {}

    def resolve(ref, where):
        ids = expand_ref(ref, by_id, by_file)
        if ids is None:
            errors.append(f"{where}: unknown hunk reference {ref!r}")
            return []
        return ids

    for ci, ch in enumerate(spec["chapters"]):
        ch.setdefault("id", f"ch{ci + 1}")
        ch["hunks"] = [i for r in ch.get("hunks", []) for i in resolve(r, f"chapter {ch['id']!r}")]
        covered.update(ch["hunks"])
    for i, b in enumerate(spec.get("bulk", [])):
        b["hunks"] = [h for r in b["hunks"] for h in resolve(r, f"bulk {i + 1}")]
        covered.update(b["hunks"])
    for where, d in spec_diagrams(spec):
        d["links"] = {k: (resolve(v, f"{where} link {k!r}") or [None])[0] for k, v in d.get("links", {}).items()}
        for p in d.get("pins", []):
            p["hunks"] = [h for r in p.get("hunks", []) for h in resolve(r, f"{where} pin {p['label']!r}")]
            # A pin's own lines: shown first in its node's spot, badged with the pin.
            if "lines" in p:
                p["lines"] = code_refs(p["lines"])
            p["excerpts"] = []
            for ref in p.get("lines", []):
                got = slice_lines(ref, by_id, by_file)
                if got is None:
                    errors.append(f"{where} pin {p['label']!r}: lines {ref!r} name no changed line in this diff "
                                  "(line refs use new-file numbers and must include a + or - line)")
                    continue
                for x in got:
                    excerpts[x["id"]] = x
                    p["excerpts"].append(x["id"])
            if not p["hunks"] and p["excerpts"]:
                p["hunks"] = list(dict.fromkeys(excerpts[x]["of"] for x in p["excerpts"]))
        # A node's code: the few changed lines behind it, shown when it is selected.
        d["code"] = {k: code_refs(v) for k, v in d.get("code", {}).items()}
        d["excerpts"] = {}
        for node, refs in d["code"].items():
            d["excerpts"][node] = []
            for ref in refs:
                got = slice_lines(ref, by_id, by_file)
                if got is None:
                    errors.append(f"{where} code {node!r}: {ref!r} names no changed line in this diff "
                                  "(line refs use new-file numbers and must include a + or - line)")
                    continue
                for x in got:
                    excerpts[x["id"]] = x
                    d["excerpts"][node].append(x["id"])
        # A node's link defaults to the hunk its code, or its pin's lines, come from.
        sources = [*d["excerpts"].items(), *((p["node"], p["excerpts"]) for p in d.get("pins", []))]
        for node, ids in sources:
            if ids and not any(k.strip().lower() == node.strip().lower() for k in d["links"]):
                d["links"][node] = excerpts[ids[0]]["of"]

    # [plain words](#hunk:REF) links inside any text field must resolve too
    def text_fields(value, where="spec"):
        if isinstance(value, str):
            yield where, value
        elif isinstance(value, dict):
            for key, child in value.items():
                yield from text_fields(child, f"{where}.{key}")
        elif isinstance(value, list):
            for i, child in enumerate(value):
                yield from text_fields(child, f"{where}[{i}]")
    for where, text in text_fields(spec):
        for ref in re.findall(r"\(#hunk:([^)\s]+)\)", text):
            resolve(ref, f"{where} link")

    noise = [h["id"] for h in data["hunks"] if h["noise"] and h["id"] not in covered]
    unexplained = [h["id"] for h in data["hunks"] if not h["noise"] and h["id"] not in covered]
    pins = collect_pins(spec)
    for _, d in spec_diagrams(spec):
        d["spots"] = diagram_spots(d)
    errors.extend(verdict_errors(spec, pins, unexplained))
    if errors:
        fail(errors)

    counts = word_count(spec)
    page = {"meta": data["meta"], "files": data["files"], "hunks": by_id, "spec": spec,
            "noise": noise, "unexplained": unexplained, "pins": pins, "excerpts": excerpts,
            "tiers": {"30s": counts["30s"], "deep": counts["deep"]},
            "map": change_map(data, spec, pins, set(unexplained))}
    template = (HERE / "template.html").read_text()
    # Escape every '<': HTML script parsing also treats '<!-- <script>' specially.
    blob = json.dumps(page).replace("<", "\\u003c")
    title = spec.get("title", "Whiteboard")
    html = template.replace("__TITLE__", title.replace("<", "&lt;")).replace("/*__DATA__*/null", blob)
    (out / "index.html").write_text(html)

    pr = spec.get("pr_description")
    if pr:
        (out / "pr-description.md").write_text(pr.strip() + "\n")

    print(f"page: {out / 'index.html'}")
    if pr:
        print(f"pr description: {out / 'pr-description.md'}")
    print(f"words: 30s {counts['30s']} (max {GLANCE_WORDS}) · deep +{counts['deep']} "
          f"(target {DEEP_WORDS_TARGET} or fewer) · {counts['notes']} behind node notes; "
          f"{sum(1 for _ in spec_diagrams(spec))} diagrams, {len(pins)} pins ({sum(p['top'] for p in pins)} top)")
    if counts["deep"] > DEEP_WORDS_TARGET:
        print("words: deep over target; turn sentences into nodes, pins or notes")
    for where, n, count in plain_language_report(spec):
        print(f"plain language: {where} has {n} code terms per 100 words (aim for 5 or fewer; "
              f"say it in everyday words and let the node link reach the code)")
    for line in code_report(spec, by_id, excerpts):
        print(line)
    in_bulk = sum(len(b["hunks"]) for b in spec.get("bulk", []))
    print(f"coverage: {len(covered)}/{len(data['hunks'])} hunks explained ({in_bulk} as bulk), "
          f"{len(noise)} structurally unchanged, {len(unexplained)} unexplained (accounting, not correctness)")
    if unexplained:
        print("unexplained hunks (assign them to a chapter or bulk group, or the page shows them in red):")
        for u in unexplained:
            print(f"  {u}")
    failed = False
    if a.check or a.shot:
        failed = check_page(out, a.shot)
    if failed:
        sys.exit(2)
    if not a.no_open:
        opener = shutil.which("xdg-open") or shutil.which("open")
        if opener:
            subprocess.Popen([opener, str(out / "index.html")], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)


def find_browser():
    for b in ("chromium", "chromium-browser", "google-chrome-stable", "google-chrome", "brave"):
        if shutil.which(b):
            return shutil.which(b)
    return None


# One shot per zoom level, code collapsed. The 30-second view must fit one screen.
SHOTS = (("screenshot.png", 1, 900), ("screenshot-deep.png", 2, 7000))


def check_page(out, shot):
    """Render the page headlessly; report errors the page recorded. Returns True on failure."""
    b = find_browser()
    if not b:
        print("check: NOT VERIFIED — no Chromium-based browser found")
        return True
    page = (out / "index.html").as_uri()
    with tempfile.TemporaryDirectory() as prof:
        base = [b, "--headless=new", "--disable-gpu", f"--user-data-dir={prof}",
                "--virtual-time-budget=25000", "--hide-scrollbars"]
        for _ in range(2):  # one retry: CDN fetches occasionally fail in headless runs
            r = subprocess.run(base + ["--dump-dom", page + "#expand"], capture_output=True, text=True, timeout=180)
            if "not loaded" not in r.stdout:
                break
        if shot:
            for name, zoom, height in SHOTS:
                subprocess.run(base + [f"--window-size=1400,{height}", f"--screenshot={out / name}",
                                       f"{page}#zoom={zoom}"], capture_output=True, text=True, timeout=180)
                print(f"screenshot: {out / name}")
    m = re.search(r'<script type="application/json" id="wb-status">(.*?)</script>', r.stdout, re.S)
    if not m:
        print("check: page did not finish rendering (CDN unreachable or script error)")
        return True
    st = json.loads(m.group(1))
    print(f"check: {st['diagrams']} diagram(s) rendered, {len(st['errors'])} error(s)")
    for e in st["errors"]:
        print(f"  {e}")
    return bool(st["errors"])


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--repo", default=".")
    c.add_argument("--base")
    c.add_argument("--head")
    c.add_argument("--worktree", action="store_true", help="diff merge-base against uncommitted working tree")
    c.add_argument("--out")
    r = sub.add_parser("render")
    r.add_argument("--out")
    r.add_argument("--no-open", action="store_true")
    r.add_argument("--check", action="store_true", help="verify diagrams render in headless Chromium")
    r.add_argument("--shot", action="store_true", help="--check plus screenshot.png (30 s) and screenshot-deep.png")
    a = p.parse_args()
    {"collect": cmd_collect, "render": cmd_render}[a.cmd](a)


if __name__ == "__main__":
    main()
