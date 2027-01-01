#!/usr/bin/env python3
"""whiteboard: turn a git diff into a diagram-led review page with two zoom levels.

  wb.py collect [--base REF] [--head REF | --worktree] [--repo DIR] [--out DIR] [--pr N] [--replace]
      Parse the diff into addressable hunks, map each hunk to the symbols it
      touches, and use difftastic (structural, tree-sitter based) to flag hunks
      with no detected structural change. Writes <out>/hunks.json and prints a
      compact listing for the agent to plan the walkthrough from (also saved as
      <out>/listing.txt): a short id per file, its role, and the lines each
      hunk changes. The default folder is named after the comparison; a folder
      holding another comparison's page is not overwritten without --replace.

  wb.py render [--out DIR] [--no-open] [--check] [--shot] [--browser PATH]
      Validate <out>/spec.json against hunks.json (every hunk must be explained,
      in a chapter or a bulk group, or flagged as noise; every reference must
      exist; a line ref holds a changed line, or names unchanged context with
      @head or @base; every text field fits its word budget; the 30-second
      tier keeps to its limit; no fact is written twice), reporting every
      problem in one pass. Slice each node's and pin's lines into key spots,
      compute the change map and the coverage by review depth, then write
      index.html and pr-description.md (a generated count of the recorded
      checks, the author's text as written, then the actions and the
      "Verification (generated)" record from the pins and evidence rows) and
      open the page. --check loads the page in a headless Chromium-based
      browser and fails on diagram or link errors, labels under 12 px or drawn
      over each other or cut off, and a 30-second view taller than one screen,
      and warns about a chapter picture too tall to share a screen with its
      pins; --shot also saves screenshot.png (30 s), screenshot-drawer.png
      (Deep with a key spot open), screenshot-ch-<id>.png (each chapter on one
      screen) and screenshot-deep.png (the whole Deep page).

Stdlib only. difftastic (`difft`) is optional but strongly recommended.
"""

import argparse
import posixpath
import codecs
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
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


def repo_name(repo):
    """The repository's own name, not the folder of a linked worktree."""
    common = git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False).strip()
    if common and Path(common).name == ".git":
        return Path(common).parent.name
    return Path(repo).name


def default_branch(repo):
    for ref in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        if git(repo, "rev-parse", "--verify", "-q", ref, check=False).strip():
            return ref
    return None


PR_SUBJECT = re.compile(r"^Merge pull request #(\d+)\b|\(#(\d+)\)$")


def identity(repo, head, pr=None):
    """Which change this is and how fresh the page is: when it was made, the
    head commit's date and subject, the PR number (given, or read from a merge
    or squash subject) and whether head is already in the default branch."""
    out = {"generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
           "head_date": None, "head_subject": None, "pr": pr, "merged": False}
    if head is None:
        return out
    log = git(repo, "log", "-1", "--format=%cI%n%s", head, check=False).splitlines()
    if len(log) == 2:
        out["head_date"], out["head_subject"] = log
        m = PR_SUBJECT.search(log[1])
        if m and not pr:
            out["pr"] = int(m.group(1) or m.group(2))
    main = default_branch(repo)
    if main:
        r = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", head, main], capture_output=True)
        out["merged"] = r.returncode == 0
    return out


def snapshot_id(mb, sha, patch=""):
    """One id per collected comparison: the resolved base and head, and for
    uncommitted work the patch itself, since no commit names it. The default
    folder and the browser's review state are both keyed by it, so a tick
    never carries over to different code."""
    h = hashlib.sha1(f"{mb}\0{sha or ''}\0".encode())
    if sha is None:
        h.update(patch.encode("utf-8", "replace"))
    return h.hexdigest()[:12]


def snapshot_name(head_label, sha, mb="", snap=""):
    """The default output folder: one per comparison. The same head against
    another base, or an uncommitted tree after another edit, gets its own."""
    if sha is None:
        return slug(f"{head_label}-wt-{snap[:8]}" if snap else head_label + "-wt")
    name = slug(head_label) if sha.startswith(head_label) else f"{slug(head_label)}-{sha[:9]}"
    return f"{name}-from-{mb[:7]}" if mb else name


def ranges(numbers):
    """Sorted line numbers -> [[first, last], ...]."""
    out = []
    for n in sorted(set(numbers)):
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


def ranges_text(rs):
    return ",".join(f"L{a}" if a == b else f"L{a}-{b}" for a, b in rs)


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
    sha = None if a.worktree else git(repo, "rev-parse", head).strip()
    given = Path(a.out).resolve() if a.out else None

    with tempfile.NamedTemporaryFile("w", suffix=".gitattributes", delete=False) as af:
        af.write(ATTRIBUTES)
    diff_args = ["-c", f"core.attributesFile={af.name}", "diff", "-M", "--no-color",
                 "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/", "-U3", mb] + ([] if a.worktree else [head])
    text = git(repo, *diff_args)
    if a.worktree:  # include untracked files
        for path in git(repo, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
            if not path or (given and (repo / path).resolve().is_relative_to(given)):
                continue
            text += "\n" + run(["git", "-C", str(repo), "diff", "--no-index", "--no-color",
                                "--src-prefix=a/", "--dst-prefix=b/", "/dev/null", path], check=False)
    os.unlink(af.name)
    snap = snapshot_id(mb, sha, text)
    out = given or CACHE / repo_name(repo) / snapshot_name(head_label, sha, mb, snap)
    # A folder that already holds a page for other code is someone's snapshot: never write over it unasked.
    if (out / "hunks.json").is_file() and any((out / f).exists() for f in ("spec.json", "index.html")) \
            and not getattr(a, "replace", False):
        try:
            prev = json.loads((out / "hunks.json").read_text()).get("meta", {})
        except (ValueError, OSError):
            prev = {}
        was = prev.get("snapshot") or (None if prev.get("worktree") else snapshot_id(prev.get("merge_base"), prev.get("head_sha")))
        if was != snap:
            sys.exit(f"wb: {out} holds the page for a different comparison "
                     f"({(prev.get('merge_base') or '?')[:9]}..{prev.get('head') or '?'}); a page is a snapshot. "
                     "Collect into a new folder, or pass --replace to write over it")
    out.mkdir(parents=True, exist_ok=True)

    def read(rev, path):
        if rev == "WORKTREE":
            p = repo / path
            return p.read_text(errors="replace") if p.is_file() else ""
        return git(repo, "show", f"{rev}:{path}", check=False)

    files_out, hunks_out, file_keys = [], [], {}
    for f in parse_diff(text):
        path = f["new"] if f["status"] != "deleted" else f["old"]
        old_text = "" if f["status"] == "added" else read(mb, f["old"])
        new_text = "" if f["status"] == "deleted" else read(head, f["new"])
        if a.worktree and f["status"] != "deleted":
            file_keys[path] = text_key(new_text)  # render rebuilds this file from the patch and checks it against this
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
                "new_lines": ranges(new_ch), "old_lines": ranges(old_ch),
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
            "fid": f"F{len(files_out) + 1}", "path": path, "old_path": f["old"], "status": f["status"], "binary": f["binary"],
            "language": language, "difftastic": sem is not None,
            "added": sum(h["added"] for h in file_hunks),
            "removed": sum(h["removed"] for h in file_hunks),
            "hunks": [h["id"] for h in file_hunks],
        })

    meta = {
        "repo": str(repo), "repo_name": repo_name(repo), "base": base, "merge_base": mb,
        "head": head_label, "worktree": a.worktree,
        "head_sha": sha, "snapshot": snap, **({"file_keys": file_keys} if a.worktree else {}),
        "commits": [] if a.worktree else git(repo, "log", "--format=%h %s", f"{mb}..{head}").splitlines(),
        "difftastic": bool(shutil.which("difft")),
        **identity(repo, None if a.worktree else head, getattr(a, "pr", None)),
    }
    (out / "hunks.json").write_text(json.dumps({"meta": meta, "files": files_out, "hunks": hunks_out}, indent=1))

    # Compact listing for the agent: everything a spec reference needs, ready to copy.
    listing = "\n".join(listing_lines(meta, files_out, hunks_out, base, mb, head_label))
    (out / "listing.txt").write_text(listing + "\n")
    print(f"out: {out}")
    print(listing)


def listing_lines(meta, files, hunks, base, mb, head_label):
    """One block per file: its short id (usable in the spec wherever its path
    is), status, size and the role the change map will give it; then each hunk
    with the exact lines it changes on each side, so a line ref can be copied
    rather than counted."""
    by_id = {h["id"]: h for h in hunks}
    total_a, total_r = sum(f["added"] for f in files), sum(f["removed"] for f in files)
    yield f"diff: {base} ({mb[:9]}) .. {head_label}   files={len(files)} hunks={len(hunks)} +{total_a} -{total_r}"
    if not meta["difftastic"]:
        yield "note: difft not found, formatting-noise detection disabled"
    for c in meta["commits"][:30]:
        yield f"commit: {c}"
    yield ("refs: F3 = the file, F3#2 = its hunk 2, F3:L10-14 = changed lines (new-file numbers), "
           "F3:L10-14@head / @base = lines as they stand at head / before; full paths work too")
    for f in files:
        yield (f"\n{f['fid']}  {f['path']}  [{f['status']}{', ' + f['language'] if f['language'] else ''}]  "
               f"+{f['added']} -{f['removed']}  role: {MAP_NAMES[file_role(f['path'])]}")
        for hid in f["hunks"]:
            h = by_id[hid]
            syms = ", ".join(f"{s['name']}{'' if s['kind'] == 'modified' else ' (' + s['kind'] + ')'}" for s in h["symbols"])
            marker = "METADATA " if h.get("type") == "metadata" else "NOISE " if h["noise"] else ""
            lines = "  ".join(x for x in (h.get("new_lines") and "new " + ranges_text(h["new_lines"]),
                                         h.get("old_lines") and "old " + ranges_text(h["old_lines"])) if x)
            yield f"  {hid:<40} +{h['added']:<4} -{h['removed']:<4} {marker}{lines}  {syms}".rstrip()


# --------------------------------------------------------------------- render

# A reference is a file plus an optional tail: `#2`, `#2-5`, `:L10-14`, `:L10@head`.
REF_TAIL = re.compile(r"(?:#\d+(?:-\d+)?|:L\d+(?:-\d+)?(?:@\w*)?)$")


def repo_path(path, ids=None, root=None):
    """The one spelling of a file: its path from the repository root, as git
    lists it. A file id (F3), `./a`, `a//b`, `a/x/../b` and an absolute path
    inside the repository all become that spelling, so every later check and
    every excerpt works from the same key. A path that leaves the repository
    keeps its `..` or leading `/` and is refused where it is used."""
    if ids and path in ids:
        return ids[path]
    if not path or not path.strip():
        return path
    clean = posixpath.normpath(path)
    if root and clean.startswith(str(root).rstrip("/") + "/"):
        clean = clean[len(str(root).rstrip("/")) + 1:]
    return clean


def outside_repo(path):
    return path.startswith("/") or path == ".." or path.startswith("../")


def canonical_refs(spec, files, root=None):
    """Rewrite every code reference in the spec to its one spelling (see
    repo_path): `F3`, `F3#2`, `./src/a.py:L10-14@head`. Done before anything
    else reads the spec, so no check ever sees the author's spelling."""
    paths = {f.get("fid") or f"F{i + 1}": f["path"] for i, f in enumerate(files)}

    def one(ref):
        if not isinstance(ref, str):
            return ref
        m = REF_TAIL.search(ref)
        head, tail = (ref[:m.start()], m.group()) if m else (ref, "")
        return repo_path(head, paths, root) + tail

    def many(value):
        return [one(r) for r in value] if isinstance(value, list) else one(value)

    def text(value):
        return re.sub(r"\(#hunk:([^)\s]+)\)", lambda m: "(#hunk:" + one(m.group(1)) + ")", value)

    def walk(value):
        if isinstance(value, str):
            return text(value)
        if isinstance(value, list):
            return [walk(v) for v in value]
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        return value

    if not isinstance(spec, dict):
        return spec
    spec = walk(spec)
    if isinstance(spec.get("roles"), dict):
        spec["roles"] = {one(k): v for k, v in spec["roles"].items()}
    for b in spec.get("bulk") or [] if isinstance(spec.get("bulk"), list) else []:
        if isinstance(b, dict) and "hunks" in b:
            b["hunks"] = many(b["hunks"])
    for ch in spec.get("chapters") or [] if isinstance(spec.get("chapters"), list) else []:
        if not isinstance(ch, dict):
            continue
        for key in ("hunks", "sampled"):
            if key in ch:
                ch[key] = many(ch[key])
        if isinstance(ch.get("hunk_notes"), dict):
            ch["hunk_notes"] = {one(k): v for k, v in ch["hunk_notes"].items()}
    for _, d in spec_diagrams(spec):
        if isinstance(d.get("links"), dict):
            d["links"] = {k: one(v) for k, v in d["links"].items()}
        if isinstance(d.get("code"), dict):
            d["code"] = {k: many(v) for k, v in d["code"].items()}
        for p in d.get("pins") or [] if isinstance(d.get("pins"), list) else []:
            if isinstance(p, dict):
                for key in ("hunks", "lines"):
                    if key in p:
                        p[key] = many(p[key])
    return spec


def new_side_changes(h):
    """New-file line numbers a hunk adds or rewrites, read from its patch."""
    n, out = h.get("new_start") or 0, []
    for line in (h.get("patch") or "").split("\n"):
        tag = line[:1]
        if tag == "+":
            out.append(n)
        if tag in (" ", "+"):
            n += 1
    return out


class RefError(ValueError):
    """A line reference that cannot be shown; the message says why and what to write."""


def touched_lines(path, a, b, by_id, by_file):
    """The lines of path within a..b (new-file numbers) that this change added
    or edited. Such lines are not "unchanged context"."""
    return ranges([n for hid in by_file.get(path, ()) for n in new_side_changes(by_id[hid]) if a <= n <= b])


def rewritten_lines(repo, old, new):
    """Line numbers of blob `new` that are not in blob `old` at the matching
    place: the lines a change added or rewrote. Each blob is named as git names
    it, `<commit>:<path>`. git compares the two as text whatever the file's
    attributes say (`-diff`, `binary`), byte for byte and line by line as it
    numbers them, so the answer never depends on a patch having been printed
    for the file, and it comes in the time git takes to diff. Every line is
    new when `old` does not exist. None when git could not compare them: no
    answer is never read as "unchanged"."""
    quiet = dict(capture_output=True, text=True, errors="replace")
    if subprocess.run(["git", "-C", str(repo), "cat-file", "-e", new], **quiet).returncode:
        return None
    if subprocess.run(["git", "-C", str(repo), "cat-file", "-e", old], **quiet).returncode:
        data = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", new], capture_output=True).stdout
        return list(range(1, data.count(b"\n") + (not data.endswith(b"\n") and bool(data)) + 1))
    r = subprocess.run(["git", "-C", str(repo), "diff", "--text", "--no-ext-diff", "--no-textconv", "--no-color",
                        "--no-renames", "-U0", old, new], **quiet)
    if r.returncode:
        return None
    out = []
    for line in r.stdout.split("\n"):
        m = HUNK_RE.match(line)
        if m:
            out.extend(range(int(m[3]), int(m[3]) + int(m[4] if m[4] is not None else 1)))
    return out


def file_lines(text):
    """A file's lines as git numbers them: a line ends at a newline and nowhere
    else, so L12 here is line 12 in the patch, the editor and `git show`."""
    lines = text.split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def text_key(text):
    """A file's text as compared between collect and render: line endings apart."""
    return hashlib.sha1(text.rstrip("\n").encode("utf-8", "replace")).hexdigest()


def patched_text(base_text, hunks):
    """The new file, rebuilt from the base file and the collected hunks. An
    uncommitted page shows its context from this, never from the disk at
    render time, which may have moved on since collect."""
    old, out, at = base_text.split("\n"), [], 0
    if old and old[-1] == "":
        old.pop()
    for h in sorted((h for h in hunks if h.get("type") != "metadata"), key=lambda h: (h["old_start"], h["new_start"])):
        lines = [l for l in (h.get("patch") or "").split("\n") if l[:1] in (" ", "+", "-")]
        takes = sum(1 for l in lines if l[:1] in " -")
        start = h["old_start"] - 1 if takes else h["old_start"]  # a pure insertion is numbered by the line before it
        out += old[at:start]
        out += [l[1:] for l in lines if l[:1] in " +"]
        at = start + takes
    return "\n".join(out + old[at:])


def nearest_changed(ref, by_id, by_file):
    """For a line ref that names no changed line: the changed lines of that
    file closest to it, so an off-by-one is fixed without recounting."""
    m = LINES_RE.match(ref)
    if not m or m["path"] not in by_file:
        return ""
    a = int(m["a"]); b = int(m["b"] or a)
    spans = [r for hid in by_file[m["path"]] for r in by_id[hid].get("new_lines") or []]
    if not spans:
        return ""
    # The closest run before the ref and the closest after it: an off-by-one can lean either way.
    before = max((r for r in spans if r[1] < a), key=lambda r: r[1], default=None)
    after = min((r for r in spans if r[0] > b), key=lambda r: r[0], default=None)
    gap = lambda r: max(r[0] - b, a - r[1])
    near = [r for r in (before, after) if r]
    near = [r for r in near if gap(r) <= min(map(gap, near)) + 2]  # the other side only when it is about as close
    return f"; the nearest changed lines are {' and '.join(ranges_text([r]) for r in near)}" if near else ""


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
LINES_RE = re.compile(r"^(?P<path>.+):L(?P<a>\d+)(?:-(?P<b>\d+))?(?:@(?P<rev>head|base))?$", re.S)
SPOT_HINT = 40  # changed lines; a spot showing more than this isn't an excerpt
CONTEXT_MAX = 40  # lines of unchanged context one ref may show


def slice_lines(ref, by_id, by_file):
    """`path:L18-24` -> one excerpt per hunk the range touches: the hunk's lines
    inside the range, with the removals that sit between them. Each excerpt is
    a valid hunk of its own. None if the reference is malformed or names no
    changed line."""
    m = LINES_RE.match(ref)
    if not m or m["rev"] or m["path"] not in by_file:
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


def context_text(rev, path, meta, by_id, by_file, cache):
    """A file as the page's snapshot has it: at the merge base, or at the head.
    Always from git objects and the collected patch; nothing is read from the
    working tree, so a page never mixes in an edit made after collect."""
    if (rev, path) in cache:
        return cache[rev, path]
    repo, mb = meta.get("repo") or ".", meta.get("merge_base")
    show = lambda sha, name: git(repo, "show", f"{sha}:{name}", check=False) if sha else ""
    if rev == "base" or not meta.get("worktree"):
        text = show(mb if rev == "base" else meta.get("head_sha"), path)
    elif path not in by_file:
        text = show(mb, path)  # the collected patch does not touch it: the base commit has it as it was collected
    else:
        hunks = [by_id[i] for i in by_file[path]]
        text = patched_text(show(mb, hunks[0].get("old_path") or path), hunks)
        if text_key(text) != (meta.get("file_keys") or {}).get(path):
            raise RefError("cannot be rebuilt from this folder's collected patch (it was collected by an older "
                           "wb.py, or the file is not plain text); run collect again, into a new folder if the "
                           "code has changed")
    cache[rev, path] = text
    return text


def slice_context(ref, meta, cache, by_id=None, by_file=None):
    """`path:L18-24@head` or `@base` -> one excerpt of lines as they stand at
    that revision of the snapshot: the unchanged code a claim depends on (a
    caller, a swallowed error), or the old behaviour a pin is about. Raises
    RefError when the lines cannot be shown as that: a path outside the
    repository or not in its one spelling, lines that are not there, and for
    @head any line this change added or edited."""
    by_id, by_file = by_id or {}, by_file or {}
    m = LINES_RE.match(ref)
    if not m or not m["rev"]:
        raise RefError("is not a line reference with @head or @base")
    path, rev = m["path"], m["rev"]
    a = int(m["a"]); b = int(m["b"] or a)
    if outside_repo(path) or repo_path(path) != path:
        raise RefError("is not a file inside this repository, named by its path from the repository root")
    if a < 1 or b < a:
        raise RefError("has a line range that runs backwards or starts before line 1")
    if b - a + 1 > CONTEXT_MAX:
        raise RefError(f"asks for {b - a + 1} lines of context (max {CONTEXT_MAX}); show the few lines the claim depends on")
    said = ("is shown as unchanged context, but this change adds or edits {} of it; "
            "drop @head so the lines show as the change they are")
    if rev == "head" and touched_lines(path, a, b, by_id, by_file):
        raise RefError(said.format(ranges_text(touched_lines(path, a, b, by_id, by_file))))
    text = context_text(rev, path, meta, by_id, by_file, cache)
    if "\0" in text:
        raise RefError("is in a binary file, which has no lines to show")
    lines = file_lines(text)
    if b > len(lines):
        raise RefError("names no lines at that revision (the file is missing there, or shorter than the range)")
    # "Unchanged" is said only of lines the two revisions were compared on and found equal. The collected patch
    # alone cannot say it: git prints none for a file marked -diff or binary, and silence is not a finding.
    # Uncommitted work needs no second comparison: its text here is the base file plus that very patch.
    if rev == "head" and not meta.get("worktree"):
        was = by_id[by_file[path][0]].get("old_path") if by_file.get(path) else None
        if ("changed", path) not in cache:
            cache["changed", path] = rewritten_lines(meta.get("repo") or ".", f"{meta.get('merge_base')}:{was or path}",
                                                     f"{meta.get('head_sha')}:{path}")
        changed = cache["changed", path]
        if changed is None:
            raise RefError("cannot be shown as unchanged context: git could not compare the file with its old text; "
                           "cite lines of a hunk instead")
        hit = ranges(n for n in changed if a <= n <= b)
        if hit:
            raise RefError(said.format(ranges_text(hit)) + ("" if any(by_id[i].get("patch") for i in by_file.get(path, ())) else
                           " (git printed no patch for this file, so there are no changed lines to cite: link its hunk instead)"))
    kept = [l[:-1] if l.endswith("\r") else l for l in lines[a - 1:b]]
    indents = [re.match(r"[ \t]*", l).group() for l in kept if l.strip()]
    cut = len(os.path.commonprefix(indents)) if indents else 0
    return [{
        "file": path, "old_path": path, "new_path": path, "symbols": [], "noise": False,
        "id": f"{path}:L{a}-{b}@{rev}", "of": None, "ref": ref, "dedent": cut, "context": rev,
        "rev": (meta.get("merge_base") if rev == "base" else meta.get("head_sha")) or "",
        "lines": f"L{a}" + (f"-{b}" if b > a else ""),
        "header": f"@@ -{a},{len(kept)} +{a},{len(kept)} @@",
        "old_start": a, "new_start": a, "added": 0, "removed": 0,
        "patch": "\n".join(" " + l[cut:] for l in kept),
    }]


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
    "tagline": 25, "top pin label": 8, "top pin text": 20, "top pin do": 8,
    "verdict.because": 40, "verdict.unverified": 40,
    "chapter title": 12, "caption": 45, "pin label": 8, "pin text": 30, "pin do": 8,
    "node note": 50, "bulk label": 6, "bulk text": 25, "bulk compared": 15,
    "evidence result": 25, "evidence label": 5, "evidence reused": 8, "verdict.scope": 25,
    "table cell": 12,
}
# A pin's consequence and its action share one budget, so an action never grows the page.
PIN_WORDS = {True: 20, False: 30}  # top pin / other pins: text + do
CAPTION_SENTENCES = 2
# Two zoom levels. 30 s shows the verdict, the tagline, the architecture
# picture and its top pins; Deep adds everything else and never restates it.
TIERS = ("30s", "deep")
# Hard limit: a 30-second view that needs reading has failed. It covers the
# tagline, the top pins with their actions, and the name of each check that
# did not pass.
GLANCE_WORDS = 80
# Deep is budgeted per chapter, not in total: more checks or more chapters
# never force a judgment to be cut. Evidence rows and node notes sit behind a
# click and are bounded per field only.
CHAPTER_WORDS = 150  # title + caption + pins + table cells of one chapter
MAX_TOP_PINS = 2
WHEN = ("before merge", "after merge")  # a pin's action: a judgment before approval, or a rollout step
EVIDENCE_KINDS = ("run", "ci", "manual", "inspection")
# How a result was obtained. The page's tally, its evidence list and the PR
# description all group by this, so the three cannot disagree. Only the first
# four hold checks that ran; reading code is never counted as a passed check.
EVIDENCE_GROUPS = {"run": "Run for this review", "reused": "Earlier result on this commit, reused",
                   "manual": "Hand-run scenario", "ci": "Earlier CI, not re-run",
                   "inspection": "Read, not run", "not run": "Not run"}
BULK_BASIS = ("mechanical", "reference", "sampled")
TABLE_ROWS, TABLE_COLS = 8, 6
NOTE_LIMIT = 75  # a node note is behind a click: over its 50-word budget is a warning, over this an error
SHINGLE = 6  # this many words in a row, found in two fields, is a restated fact
VERDICTS = ("ready to merge", "changes needed", "insufficient evidence")
PIN_KINDS = ("blocker", "risk", "question", "decision")
LEVELS = ("low", "medium", "high")
BASES = ("documented", "inferred", "unknown")
STATUSES = ("passed", "failed", "blocked", "skipped")
RANK = {None: 0, "low": 1, "medium": 2, "high": 3}
MAP_ROLES = ("logic", "tests", "docs", "build", "bulk")  # "bulk" = copied, generated or mechanical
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


def evidence_group(e):
    if e.get("kind") == "inspection":
        return "inspection"
    if e.get("status") in ("skipped", "blocked"):
        return "not run"
    if e.get("kind") == "ci":
        return "ci"
    return "reused" if e.get("reused") else e.get("kind", "run")


def words(text):
    text = re.sub(r"\]\(#hunk:[^)]*\)", "]", text or "")  # link targets aren't prose
    return len(re.findall(r"\S+", text))


def sentences(text):
    text = re.sub(r"`[^`]*`|\]\([^)]*\)", "", text or "")
    return len(re.findall(r"[.!?](?=\s|$)", text.strip())) or (1 if text.strip() else 0)


def code_density(text):
    """Bare identifiers per 100 words. A backtick span is a command, flag or
    file the reader would type: it counts as one word and never as jargon."""
    text = re.sub(r"\]\(#hunk:[^)]*\)", "]", text or "")
    spans = re.findall(r"`[^`]+`", text)
    rest = re.sub(r"`[^`]+`", " ", text)
    count = len(re.findall(r"[A-Za-z']+", rest)) + len(spans)
    return len(CODE_TERM.findall(rest)) * 100 / max(count, 1), count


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
            yield "30s", f"{where} pin {i + 1} do", "top pin do", p.get("do")
    evidence = [e for e in verdict.get("evidence") or [] if isinstance(e, dict)]
    first = {id(e) for e in named_gaps(evidence)}
    named = lambda e: id(e) in first
    for i, e in enumerate(evidence):  # the checks that did not pass and are named on the first screen
        if named(e):
            yield "30s", f"evidence {i + 1} label", "evidence label", e.get("label")
    yield "deep", "verdict.because", "verdict.because", verdict.get("because")
    yield "deep", "verdict.unverified", "verdict.unverified", verdict.get("unverified")
    yield "evidence", "verdict.scope", "verdict.scope", verdict.get("scope")
    for i, e in enumerate(evidence):
        yield "evidence", f"evidence {i + 1} result", "evidence result", e.get("result")
        yield "evidence", f"evidence {i + 1} reused", "evidence reused", e.get("reused")
        if not named(e):
            yield "evidence", f"evidence {i + 1} label", "evidence label", e.get("label")
    for i, b in enumerate(spec.get("bulk") or []):
        if isinstance(b, dict):
            yield "deep", f"bulk {i + 1} label", "bulk label", b.get("label")
            yield "deep", f"bulk {i + 1} text", "bulk text", b.get("text")
            yield "deep", f"bulk {i + 1} compared", "bulk compared", b.get("compared")
    for ch in spec.get("chapters") or []:
        if isinstance(ch, dict):
            yield "deep", f"chapter {ch.get('id')!r} title", "chapter title", ch.get("title")
            yield "deep", f"chapter {ch.get('id')!r} caption", "caption", ch.get("caption")
    for where, d in spec_diagrams(spec):
        for label, note in (d.get("notes") or {}).items() if isinstance(d.get("notes"), dict) else ():
            yield "deep", f"{where} note {label!r}", "node note", note
        table = d.get("table") if isinstance(d.get("table"), dict) else {}
        for r, row in enumerate(table.get("rows") or []):
            for c, cell in enumerate(row.get("cells") or [] if isinstance(row, dict) else []):
                yield "deep", f"{where} table row {r + 1} cell {c + 1}", "table cell", cell
    for where, i, p in pins:
        if p.get("top") is not True:
            yield "deep", f"{where} pin {i + 1} label", "pin label", p.get("label")
            yield "deep", f"{where} pin {i + 1} text", "pin text", p.get("text")
            yield "deep", f"{where} pin {i + 1} do", "pin do", p.get("do")


NAMED_GAPS = 2  # checks that did not pass, named on the first screen; more are counted by status


def named_gaps(evidence):
    """The checks that did not pass which the first screen names: failures
    first, then blocked, then skipped. Any others are counted beside them and
    listed one click away, so ten skipped checks cannot push the picture off
    the screen."""
    gaps = [e for e in evidence if isinstance(e, dict) and e.get("kind") != "inspection"
            and e.get("status") in ("failed", "blocked", "skipped")]
    return sorted(gaps, key=lambda e: ("failed", "blocked", "skipped").index(e["status"]))[:NAMED_GAPS]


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
    counts = {"30s": 0, "deep": 0, "notes": 0, "evidence": 0}
    for tier, _, key, text in visible_fields(spec):
        if isinstance(text, str):
            counts["notes" if key == "node note" else tier] += words(text)
    return counts


def chapter_words(spec):
    """Visible words per chapter: its title, caption, pins and table cells."""
    out = {}
    for ch in spec.get("chapters") or []:
        if not isinstance(ch, dict):
            continue
        d = ch.get("diagram") if isinstance(ch.get("diagram"), dict) else {}
        texts = [ch.get("title"), ch.get("caption")]
        for p in d.get("pins") or []:
            texts += [p.get(k) for k in ("label", "text", "do")] if isinstance(p, dict) else []
        for row in ((d.get("table") or {}).get("rows") or []) if isinstance(d.get("table"), dict) else []:
            texts += row.get("cells") or [] if isinstance(row, dict) else []
        out[ch.get("id")] = sum(words(t) for t in texts if isinstance(t, str))
    return out


def shingles(text):
    text = re.sub(r"\]\(#hunk:[^)]*\)", "]", text)
    tokens = re.findall(r"[a-z0-9']+", text.lower())
    return {" ".join(tokens[i:i + SHINGLE]) for i in range(len(tokens) - SHINGLE + 1)}


def repetition_errors(spec, warnings=None):
    """Each fact is written once. Deep adds to the 30-second view; a pin, note
    or caption that restates another field is refused."""
    seen, errors, warnings = {}, [], [] if warnings is None else warnings
    for tier, where, _, text in visible_fields(spec):
        if not isinstance(text, str):
            continue
        own = shingles(text)
        clash = next((s for s in sorted(own) if s in seen and seen[s][1] != where), None)
        if clash:
            first_tier, first = seen[clash]
            hint = ("Deep adds to the 30-second view and never restates it"
                    if first_tier != tier else "say it once, where it belongs")
            # The verdict's reason may need a pin's condition to be true on its own: that pair is the author's call.
            soft = "verdict.because" in (where, first) and " pin " in where + first
            (warnings if soft else errors).append(f"repeat: {where} restates {first} (\"{clash} …\"); {hint}")
        for s in own:
            seen.setdefault(s, (tier, where))
    return errors


def top_pin_errors(spec):
    """The 30-second view shows 1-2 top pins on the After picture, the only
    one it draws, and no pin left for Deep is more severe than one it shows.
    Ties stay in Deep at their true severity; the strip counts them by level."""
    pins = [(where, p) for where, d in spec_diagrams(spec) for p in d.get("pins") or [] if isinstance(p, dict)]
    errors = [f"{where}: \"top\" must be true or absent" for where, p in pins if p.get("top") not in (None, True)]
    top = [(where, p) for where, p in pins if p.get("top") is True]
    if len(top) > MAX_TOP_PINS:
        errors.append(f"{len(top)} top pins; the 30-second view shows at most {MAX_TOP_PINS}")
    for where, p in top:
        if where != "architecture.after":
            errors.append(f"{where}: top pin {p.get('label')!r} must sit on architecture.after, "
                          "the only picture shown at 30 seconds; add a node for it there")
    if pins and not top:
        errors.append("mark the 1-2 pins that matter most \"top\": true; they are the 30-second view's only pins")
    elif top:
        _, weakest = max(top, key=lambda t: pin_rank(t[1]))
        for where, p in pins:
            if p.get("top") is not True and pin_rank(p) < pin_rank(weakest):
                errors.append(f"{where}: pin {p.get('label')!r} is more severe than top pin {weakest.get('label')!r}; "
                              "the 30-second view must show the most severe pins")
    return errors


ACTION_FILLER = {"the", "a", "an", "your", "then", "and", "or", "before", "after", "to", "in", "on", "of", "it", "its",
                 "for", "with", "both", "open", "any", "all", "each", "every", "this", "that", "you"}


def action_words(text):
    """An action's content words, roughly stemmed: "Send open drafts before
    updating" -> send, draft, updat."""
    out = []
    for w in re.findall(r"[a-z0-9']+", text.lower()):
        if w in ACTION_FILLER:
            continue
        for suffix in ("ing", "ed", "es", "s", "e"):
            if w.endswith(suffix) and len(w) - len(suffix) >= 3:
                w = w[:-len(suffix)]
                break
        out.append(w)
    return out


def action_key(p):
    """What makes two actions the same stop: the same words, markup and case
    apart, in the same phase. The page keys a stop's tick by it too."""
    return (p.get("when") or WHEN[0], " ".join(re.findall(r"[a-z0-9']+", p["do"].lower())))


def action_pairs(spec):
    """(where, pin, earlier pin, identical) for each pin whose action repeats
    an earlier one. Identical actions are one stop written twice. Actions that
    only share a verb and most words may be two real steps (staging and
    production), so those are for the author to judge."""
    acts = [(where, p, action_words(p["do"])) for where, d in spec_diagrams(spec)
            for p in d.get("pins") or [] if isinstance(p, dict) and is_text(p.get("do"))]
    def alike(a, b):
        return a and b and a[0] == b[0] and len(set(a) & set(b)) >= max(2, -(-3 * min(len(set(a)), len(set(b))) // 5))

    for i, (where, p, a) in enumerate(acts):
        # An identical earlier action wins over one that only reads alike, wherever each sits in the list.
        same = next((q for _, q, _ in acts[:i] if action_key(p) == action_key(q)), None)
        near = same or next((q for _, q, b in acts[:i] if alike(a, b)), None)
        if near:
            yield where, p, near, same is not None


def action_errors(spec):
    """One action is one stop on the review route: the same action on two pins
    makes the reader do it twice and every count of the work disagree."""
    return [f"{where}: pin {p.get('label')!r} repeats the action of pin {q.get('label')!r} (\"{p['do']}\"); "
            "several findings can support one action: keep it on one pin and drop this \"do\""
            for where, p, q, same in action_pairs(spec) if same]


def action_warnings(spec):
    return [f"actions: pin {p.get('label')!r} (\"{p['do']}\") reads like pin {q.get('label')!r} (\"{q['do']}\"). "
            "If they are one step, keep the action on one pin; two real steps stay as they are"
            for _, p, q, same in action_pairs(spec) if not same]


def review_route(pins):
    """The ordered list of things to do, the single source for every count of
    the reader's work: judgments first (most severe first), then rollout
    steps. The page's strip, next step, route and progress and the PR
    description's action sections are all this list."""
    after = lambda p: p.get("when") == "after merge"
    # Judgments by severity; rollout steps in the order the spec lists them, since one may depend on another.
    return sorted((p for p in pins if p.get("do")),
                  key=lambda p: (after(p), p.get("order", 0) if after(p) else pin_rank(p), p.get("n", 0)))


def pin_rank(p):
    """Severity order, most severe first; matches the page's PIN_ORDER."""
    key = p.get("level") if p.get("kind") == "risk" else p.get("kind")
    return {"blocker": 0, "high": 1, "medium": 2, "question": 3, "low": 4, "decision": 5}.get(key, 6)


def diagram_errors(where, d):
    errors = []
    if not isinstance(d, dict) or ("table" in d) == is_text(d.get("mermaid")):
        return [f"{where}: diagram needs a mermaid source, or a table instead (one of the two)"]
    if "table" in d:
        errors += table_errors(where, d)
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
        if "do" in p and not is_text(p["do"]):
            errors.append(f"{at}: do must be non-empty text: what the reader does, starting with a verb")
        if "see" in p and not (is_text(p["see"]) and "/" in p["see"]):
            errors.append(f"{at}: see names the key spot that proves or limits this pin, as \"<chapter id>/<node or row label>\"")
        if "when" in p and (p["when"] not in WHEN or "do" not in p):
            errors.append(f"{at}: when must be one of {', '.join(WHEN)}, and goes with a \"do\"")
        if p.get("top") is True and not is_text(p.get("do")):
            errors.append(f"{at}: a top pin needs \"do\": the reader's action in at most "
                          f"{BUDGET['top pin do']} words, starting with a verb")
        if is_text(p.get("text")) and is_text(p.get("do")):
            top = p.get("top") is True
            both = words(p["text"]) + words(p["do"])
            if both > PIN_WORDS[top]:
                errors.append(f"budget: {at} text and do have {both} words together (max {PIN_WORDS[top]}"
                              f"{' at 30s' if top else ''}); the action shares the pin's budget")
        if not isinstance(p.get("hunks", []), list) or not all(isinstance(r, str) for r in p.get("hunks", [])):
            errors.append(f"{at}: hunks must be a list of strings")
        if not line_refs_ok(p.get("lines", [])):
            errors.append(f"{at}: lines must be line refs like [\"path:L18-24\"] (new-file line numbers), "
                          "or [] for an area")
    if "table" in d and not errors:
        rows = {r["label"].strip().lower() for r in d["table"]["rows"]}
        for kind, labels in (("links", d.get("links", {})), ("notes", d.get("notes", {})), ("code", d.get("code", {})),
                             ("pins", [p.get("node") for p in pins if isinstance(p, dict)])):
            for label in labels:
                if isinstance(label, str) and label.strip().lower() not in rows:
                    errors.append(f"{where}: {kind} name {label!r}, which is not a row of the table")
    return errors


def table_errors(where, d):
    """A comparison table in place of a picture: one row per state, surface or
    case, one column per thing compared. Rows take pins, notes and code the
    way diagram nodes do."""
    t = d["table"]
    if (not isinstance(t, dict) or not isinstance(t.get("columns"), list) or not isinstance(t.get("rows"), list)
            or not all(is_text(c) for c in t.get("columns", []))):
        return [f"{where}: table needs columns (texts) and rows"]
    errors = []
    cols, rows = t["columns"], t["rows"]
    if not 2 <= len(cols) <= TABLE_COLS or not 2 <= len(rows) <= TABLE_ROWS:
        errors.append(f"{where}: a table has 2-{TABLE_COLS} columns and 2-{TABLE_ROWS} rows; "
                      "past that it is a document, not a picture")
    seen = set()
    for i, r in enumerate(rows):
        at = f"{where} table row {i + 1}"
        if (not isinstance(r, dict) or not is_text(r.get("label")) or not isinstance(r.get("cells"), list)
                or len(r["cells"]) != len(cols) - 1 or not all(isinstance(c, str) for c in r["cells"])):
            errors.append(f"{at}: needs a label and {len(cols) - 1} cells, one per column after the first")
            continue
        if r.get("status") not in (None, "added", "changed", "removed"):
            errors.append(f"{at}: status must be added, changed or removed")
        if r["label"].strip().lower() in seen:
            errors.append(f"{at}: label {r['label']!r} is used twice")
        seen.add(r["label"].strip().lower())
    return errors


def spec_errors(spec):
    """Structure and word-budget errors, all in one pass: a draft over several
    budgets hears about every one of them at once."""
    errors = structure_errors(spec)
    if not isinstance(spec, dict):
        return errors
    broken = any(not e.startswith("budget:") for e in errors)
    try:  # a field over its budget is reported even beside a structural error
        for tier, where, key, text in visible_fields(spec):
            limit = NOTE_LIMIT if key == "node note" else BUDGET[key]
            if isinstance(text, str) and words(text) > limit:
                errors.append(f"budget: {where} has {words(text)} words (max {limit}"
                              f"{' at 30s' if tier == '30s' else ''}); cut it, or move detail into a node note")
    except (AttributeError, TypeError, KeyError):
        pass  # too malformed to walk: the structural errors above say why
    if broken:
        return errors  # the totals and cross-field rules below need a well-formed spec
    glance = word_count(spec)["30s"]
    if glance > GLANCE_WORDS:
        errors.append(f"budget: the 30-second view has {glance} words (max {GLANCE_WORDS}); "
                      "shorten the tagline or the top pins")
    return errors + top_pin_errors(spec) + action_errors(spec) + repetition_errors(spec)


def inline(text):
    """Author text placed inside one markdown line: on one line."""
    return " ".join(str(text).split())


def code_span(text):
    """An inline code span that shows text exactly, whatever backticks it holds."""
    ticks = "`" * (max(map(len, re.findall(r"`+", text)), default=0) + 1)
    pad = " " if text[:1] == "`" or text[-1:] == "`" else ""
    return f"{ticks}{pad}{text}{pad}{ticks}"


def structure_errors(spec):
    """Shape errors, plus the budgets that are part of a field's shape."""
    if not isinstance(spec, dict):
        return ["spec must be a JSON object"]
    errors = [f"{k!r} is retired in the diagram-led format; use {v}" for k, v in RETIRED.items() if k in spec]
    roles = spec.get("roles", {})
    if not isinstance(roles, dict) or not all(isinstance(k, str) and v in MAP_ROLES for k, v in roles.items()):
        errors.append(f"roles must map file paths to one of {', '.join(MAP_ROLES)}")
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
        if "scope" in verdict and not is_text(verdict["scope"]):
            errors.append("verdict.scope must be non-empty text: the revision and directory the commands ran in, said once")
        for i, e in enumerate(evidence):
            at = f"evidence {i + 1}"
            kind = e.get("kind", "run") if isinstance(e, dict) else None
            if (not isinstance(e, dict) or not is_text(e.get("command")) or not is_text(e.get("result"))
                    or (kind != "inspection" and e.get("status") not in STATUSES)):
                errors.append(f"each evidence entry needs command, status ({'/'.join(STATUSES)}) and result")
                continue
            if kind not in EVIDENCE_KINDS:
                errors.append(f"{at}: kind must be one of {', '.join(EVIDENCE_KINDS)}")
            if kind == "inspection" and "status" in e:
                errors.append(f"{at}: an inspection is a reading, not a check that passed or failed: leave out "
                              "\"status\". Its result says what the code does; a problem it found is a pin")
            if kind in ("run", "ci") and not e["command"].isprintable():
                # Printable characters only: the one rule covers every line break, control character and
                # invisible character (a no-break space, a zero-width or direction mark), listed or not.
                errors.append(f"{at}: command is one command on one line, ready to paste; this one has a line break, "
                              "a control character or an invisible character. Give each command its own evidence row")
            elif kind in ("run", "ci") and e["command"] != e["command"].strip():
                errors.append(f"{at}: command starts or ends with a space; give the raw command")
            if kind in ("run", "ci") and "`" in e["command"]:
                errors.append(f"{at}: command is the raw command, ready to paste: no backticks or notes inside it. "
                              "Say the revision and directory once in verdict.scope, the rest in result")
            if "reused" in e and (not is_text(e["reused"]) or kind not in ("run", "manual")
                                  or e.get("status") in ("skipped", "blocked")):
                errors.append(f"{at}: reused says where an earlier result on this same commit comes from "
                              "(\"first review, 30 Dec\"); only a run or manual row that produced a result takes it")
            if "label" in e and not is_text(e["label"]):
                errors.append(f"{at}: label must be non-empty text")
            if kind != "inspection" and e["status"] != "passed" and not is_text(e.get("label")):
                errors.append(f"{at}: a check that did not pass needs a label of at most "
                              f"{BUDGET['evidence label']} words (\"full local check\"); the first screen names it")
    bulk = spec.get("bulk", [])
    if not isinstance(bulk, list):
        errors.append("bulk must be a list")
        bulk = []
    for i, b in enumerate(bulk):
        if (not isinstance(b, dict) or not is_text(b.get("label")) or not is_text(b.get("text"))
                or not isinstance(b.get("hunks"), list) or not b["hunks"]
                or not all(isinstance(r, str) for r in b["hunks"])):
            errors.append(f"bulk {i + 1}: needs label, text and a non-empty hunks list")
        elif "role" in b and b["role"] not in MAP_ROLES:
            errors.append(f"bulk {i + 1}: role must be one of {', '.join(MAP_ROLES)}")
        elif b.get("basis") not in BULK_BASIS:
            errors.append(f"bulk {i + 1}: basis must be one of {', '.join(BULK_BASIS)}: mechanical (copied or "
                          "generated, proved by a comparison you name in \"compared\"), reference (documents read as "
                          "context) or sampled (not read line by line; the text says what you did read)")
        elif (b["basis"] == "mechanical") != is_text(b.get("compared")):
            errors.append(f"bulk {i + 1}: \"mechanical\" is a claim you checked: give \"compared\" (what you compared "
                          "it with and the result: \"regenerated with npm ci: identical\"), and only then. Read but "
                          "not compared is \"sampled\", or a chapter's hunk; its change-map role stays \"bulk\" by path")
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
        if not is_text(ch.get("title")):
            errors.append(f"{at}: title must be non-empty text")
        if "caption" in ch and not is_text(ch["caption"]):
            errors.append(f"{at}: caption must be non-empty text, or left out when the picture says it all")
        if "diagram" not in ch:
            errors.append(f"{at}: every chapter needs exactly one diagram")
        else:
            errors += diagram_errors(at, ch["diagram"])
        for key in ("hunks", "sampled"):
            if not isinstance(ch.get(key, []), list) or not all(isinstance(r, str) for r in ch.get(key, [])):
                errors.append(f"{at}: {key} must be a list of strings")
        if "group" in ch and not is_text(ch["group"]):
            errors.append(f"{at}: group must be non-empty text")
        if is_text(ch.get("caption")) and sentences(ch["caption"]) > CAPTION_SENTENCES:
            errors.append(f"{at}: caption has {sentences(ch['caption'])} sentences; "
                          f"keep {CAPTION_SENTENCES} and move the rest into node notes")
    if "pr_description" in spec and not isinstance(spec["pr_description"], str):
        errors.append("pr_description must be text (markdown), or left out")
    return errors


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
    for i, p in enumerate(pins):
        p["order"] = i  # as the spec lists them
    pins.sort(key=lambda p: not p["top"])  # stable: page order within each tier
    for i, p in enumerate(pins):
        p["n"] = i + 1
    return pins


def link_proof(spec, pins):
    """A pin's "see" points at the key spot, in a chapter, that proves or
    limits it. The spot then shows the pin's number as a way back, so a reader
    who starts in that chapter finds the warning and its action. Returns the
    errors for targets that do not exist."""
    errors = []
    chapters = {ch["id"]: ch for ch in spec["chapters"]}
    for p in pins:
        if "see" not in p:
            continue
        cid, _, node = p["see"].partition("/")
        ch = chapters.get(cid.strip())
        spots = ch["diagram"].get("spots", []) if ch else []
        spot = next((s for s in spots if s["node"].strip().lower() == node.strip().lower()), None)
        if spot is None:
            have = ", ".join(repr(s["node"]) for s in spots) or "none"
            errors.append(f"pin {p['label']!r}: see {p['see']!r} is not a key spot" + (
                f" of chapter {cid!r} (nodes with code there: {have})" if ch else
                f"; no chapter has the id {cid!r} (ids: {', '.join(map(repr, chapters))})"))
            continue
        p["see"] = {"dock": f"ch-{ch['id']}", "node": spot["node"], "chapter": ch["title"]}
        spot.setdefault("refs", []).append(p["n"])
    return errors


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


def spec_warnings(spec):
    """What render says without refusing: the author's call, made knowingly."""
    out = [f"words: {where} has {words(text)} words (aim for {BUDGET[key]}; over {NOTE_LIMIT} is refused)"
           for _, where, key, text in visible_fields(spec)
           if key == "node note" and isinstance(text, str) and BUDGET[key] < words(text) <= NOTE_LIMIT]
    repetition_errors(spec, out)
    return out + action_warnings(spec)


# Roles for the change map. Order matters: a lockfile under docs/ is bulk,
# a markdown file under tests/ is docs.
ROLE_PATTERNS = [
    ("bulk", re.compile(r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|Cargo\.lock"
                        r"|poetry\.lock|uv\.lock|Pipfile\.lock|Gemfile\.lock|composer\.lock|go\.sum|flake\.lock)$"
                        r"|\.min\.(js|css)$|\.snap$|_pb2\.py$|\.pb\.go$"
                        r"|(^|/)(vendor|third_party|generated|__generated__)/")),
    ("docs", re.compile(r"\.(md|mdx|rst|adoc|txt)$|(^|/)(LICENSE|NOTICE|CHANGELOG)[^/]*$", re.I)),
    # Tests include what only tests use: fixtures, mocks, recorded data.
    ("tests", re.compile(r"(^|/)(tests?|__tests__|spec|specs|fixtures?|testdata|__mocks__|__fixtures__|e2e)/"
                         r"|(^|/)(test_[^/]*|conftest\.py)$|_test\.\w+$|\.(test|spec)\.\w+$")),
    ("docs", re.compile(r"(^|/)docs?/")),
    # Build and CI: it decides what runs, but none of it ships.
    ("build", re.compile(r"(^|/)(\.github|\.circleci|\.buildkite)/|(^|/)bin/check[^/]*$"
                         r"|(^|/)(Makefile|Justfile|Dockerfile|\.gitlab-ci\.yml|package\.json|pyproject\.toml"
                         r"|setup\.(py|cfg)|tox\.ini|\.pre-commit-config\.yaml)$")),
]


def file_role(path, roles=None):
    """A file's role on the change map. Path rules guess; the spec's `roles`
    corrects them (a test rig that is not named like a test)."""
    if roles and path in roles:
        return roles[path]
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
    areas, roles, pinned = {}, spec.get("roles") or {}, {}
    for p in pins:
        for h in p.get("hunks") or []:
            pinned[h] = min(pinned.get(h, 9), pin_rank(p))
    for f in data["files"]:
        ids = [h for h in f["hunks"] if h in hunks]
        groups = {bulk_of.get(h) for h in ids}
        group = spec["bulk"][next(iter(groups))] if ids and None not in groups and len(groups) == 1 else {}
        if f["path"] in roles:
            role = roles[f["path"]]
        elif "role" in group or group.get("basis") == "mechanical":
            role = group.get("role", "bulk")
        elif ids and all(hunks[h]["noise"] for h in ids):
            role = "noise"
        else:
            role = file_role(f["path"])
        # A click lands on what most needs a look: an unexplained hunk, else the most severely pinned one.
        target = min(ids, key=lambda h: (h not in unexplained, pinned.get(h, 9), ids.index(h)), default=None)
        areas.setdefault(area_of(f["path"]), []).append({
            "path": f["path"], "status": f["status"], "role": role,
            "lines": f["added"] + f["removed"], "added": f["added"], "removed": f["removed"],
            "risk": max((risk.get(h) for h in ids), key=lambda r: RANK[r], default=None),
            "chapters": sorted({chapter_of[h] for h in ids if h in chapter_of}),
            "bulk": sorted({bulk_of[h] for h in ids if h in bulk_of}),
            "unexplained": sum(h in unexplained for h in ids),
            "hunk": target,
        })
    out = [{"name": name, "lines": sum(f["lines"] for f in files),
            "files": sorted(files, key=lambda f: -f["lines"])} for name, files in areas.items()]
    return sorted(out, key=lambda a: -a["lines"])


def loose_reference_errors(spec, by_id, by_file):
    """Hunk references that do not exist, found without assuming the rest of
    the spec is well formed: a structural error must not hide them."""
    errors = []
    groups = [(f"chapter {c.get('id', i + 1)!r}", c.get(k)) for i, c in enumerate(spec.get("chapters") or [])
              if isinstance(c, dict) for k in ("hunks", "sampled")] if isinstance(spec.get("chapters"), list) else []
    groups += [(f"bulk {i + 1}", b.get("hunks")) for i, b in enumerate(spec.get("bulk") or [])
               if isinstance(b, dict)] if isinstance(spec.get("bulk"), list) else []
    for where, refs in groups:
        for ref in refs if isinstance(refs, list) else []:
            if isinstance(ref, str) and expand_ref(ref, by_id, by_file) is None:
                errors.append(f"{where}: unknown hunk reference {ref!r}")
    return errors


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

    spec = canonical_refs(spec, data["files"], data["meta"].get("repo"))
    browser = find_browser(getattr(a, "browser", None)) if a.check or a.shot else None
    if (a.check or a.shot) and not browser:
        print(NO_BROWSER)
    if structure_errors(spec) and any(not e.startswith("budget:") for e in structure_errors(spec)):
        ids, by_path = {h["id"] for h in data["hunks"]}, {}
        for h in data["hunks"]:
            by_path.setdefault(h["file"], []).append(h["id"])
        fail(spec_errors(spec) + loose_reference_errors(spec, ids, by_path))
    # From here every problem is collected and reported together, once.
    errors = spec_errors(spec)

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

    # Each hunk has one owner for the accounting: the first chapter that lists
    # it, else its bulk group. Other chapters may link to it; it counts once.
    owner, depth = {}, {}
    for ci, ch in enumerate(spec["chapters"]):
        ch.setdefault("id", f"ch{ci + 1}")
        ch["hunks"] = list(dict.fromkeys(i for r in ch.get("hunks", []) for i in resolve(r, f"chapter {ch['id']!r}")))
        ch["sampled"] = list(dict.fromkeys(i for r in ch.get("sampled", [])
                                           for i in resolve(r, f"chapter {ch['id']!r} sampled")))
        for h in ch["sampled"]:
            if h not in ch["hunks"]:
                errors.append(f"chapter {ch['id']!r}: sampled names {h}, which is not among its hunks")
        covered.update(ch["hunks"])
        for h in ch["hunks"]:
            if h not in owner:
                owner[h] = ch["id"]
                depth[h] = "sampled" if h in ch["sampled"] else "read"
    for i, b in enumerate(spec.get("bulk", [])):
        b["hunks"] = list(dict.fromkeys(h for r in b["hunks"] for h in resolve(r, f"bulk {i + 1}")))
        covered.update(b["hunks"])
        for h in b["hunks"]:
            if h not in owner:
                owner[h] = f"bulk {i + 1}"
                depth[h] = b["basis"]
    for path in spec.get("roles") or {}:
        if path not in by_file:
            errors.append(f"roles: {path!r} is not a file in this diff")
    context_cache = {}

    why = {}

    def excerpt(ref):
        if not LINES_RE.match(ref)["rev"]:
            return slice_lines(ref, by_id, by_file)
        try:
            return slice_context(ref, data["meta"], context_cache, by_id, by_file)
        except RefError as e:
            why[ref] = str(e)

    def no_lines(where, ref):
        if ref in why:
            return f"{where}: {ref!r} {why[ref]}"
        return (f"{where}: {ref!r} names no changed line in this diff (line refs use new-file numbers and must "
                "include a + or - line; for unchanged code a claim depends on, add @head or @base)"
                + nearest_changed(ref, by_id, by_file))
    for where, d in spec_diagrams(spec):
        d["links"] = {k: (resolve(v, f"{where} link {k!r}") or [None])[0] for k, v in d.get("links", {}).items()}
        for p in d.get("pins", []):
            p["hunks"] = [h for r in p.get("hunks", []) for h in resolve(r, f"{where} pin {p['label']!r}")]
            # A pin's own lines: shown first in its node's spot, badged with the pin.
            if "lines" in p:
                p["lines"] = code_refs(p["lines"])
            p["excerpts"] = []
            for ref in p.get("lines", []):
                got = excerpt(ref)
                if got is None:
                    errors.append(no_lines(f"{where} pin {p['label']!r} lines", ref))
                    continue
                for x in got:
                    excerpts[x["id"]] = x
                    p["excerpts"].append(x["id"])
            if not p["hunks"] and p["excerpts"]:
                p["hunks"] = list(dict.fromkeys(excerpts[x]["of"] for x in p["excerpts"] if excerpts[x]["of"]))
        # A node's code: the few changed lines behind it, shown when it is selected.
        d["code"] = {k: code_refs(v) for k, v in d.get("code", {}).items()}
        d["excerpts"] = {}
        for node, refs in d["code"].items():
            d["excerpts"][node] = []
            for ref in refs:
                got = excerpt(ref)
                if got is None:
                    errors.append(no_lines(f"{where} code {node!r}", ref))
                    continue
                for x in got:
                    excerpts[x["id"]] = x
                    d["excerpts"][node].append(x["id"])
        # A node's link defaults to the hunk its code, or its pin's lines, come from.
        sources = [*d["excerpts"].items(), *((p["node"], p["excerpts"]) for p in d.get("pins", []))]
        for node, ids in sources:
            ids = [x for x in ids if excerpts[x]["of"]]  # context excerpts come from no hunk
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

    # What a chapter's spots and pins show is part of that chapter for the reader, whoever owns the
    # hunk in the accounting: list it there as a link, never as a second card or a second count.
    for ch in spec["chapters"]:
        d = ch.get("diagram") if isinstance(ch.get("diagram"), dict) else {}
        shown = [x for ids in d.get("excerpts", {}).values() for x in ids] + [x for p in d.get("pins", []) for x in p.get("excerpts", [])]
        ch["linked"] = [h for h in dict.fromkeys(excerpts[x]["of"] for x in shown) if h and h not in ch["hunks"]]
    noise = [h["id"] for h in data["hunks"] if h["noise"] and h["id"] not in covered]
    unexplained = [h["id"] for h in data["hunks"] if not h["noise"] and h["id"] not in covered]
    pins = collect_pins(spec)
    for _, d in spec_diagrams(spec):
        d["spots"] = diagram_spots(d)
    errors.extend(link_proof(spec, pins))
    errors.extend(verdict_errors(spec, pins, unexplained))
    if errors:
        fail(errors)

    counts = word_count(spec)
    coverage = {k: sum(1 for h in data["hunks"] if depth.get(h["id"]) == k) for k in ("read", *reversed(BULK_BASIS))}
    coverage.update(total=len(data["hunks"]), noise=len(noise), unexplained=len(unexplained))
    first = {id(e) for e in named_gaps(spec["verdict"]["evidence"])}
    for e in spec["verdict"]["evidence"]:
        e["group"], e["named"] = evidence_group(e), id(e) in first
    if spec.get("pr_description"):
        spec["pr_description"] = pr_description(spec, pins, data["meta"])
    page = {"meta": data["meta"], "files": data["files"], "hunks": by_id, "spec": spec,
            "noise": noise, "unexplained": unexplained, "pins": pins, "excerpts": excerpts,
            "route": [p["n"] for p in review_route(pins)], "evidence_groups": EVIDENCE_GROUPS, "depth": depth,
            "tiers": {"30s": counts["30s"], "deep": counts["deep"]}, "coverage": coverage,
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
    elif (out / "pr-description.md").exists():
        (out / "pr-description.md").unlink()  # this spec has none: an earlier render's body would mislead

    print(f"page: {out / 'index.html'}")
    if pr:
        print(f"pr description: {out / 'pr-description.md'}")
    print(f"words: 30s {counts['30s']} (max {GLANCE_WORDS}) · deep +{counts['deep']} · "
          f"{counts['notes']} behind node notes · {counts['evidence']} in evidence rows; "
          f"{sum(1 for _ in spec_diagrams(spec))} diagrams, {len(pins)} pins ({sum(p['top'] for p in pins)} top)")
    for cid, n in chapter_words(spec).items():
        if n > CHAPTER_WORDS:
            print(f"words: chapter {cid!r} shows {n} words (aim for {CHAPTER_WORDS} or fewer per chapter); "
                  "turn sentences into nodes, rows or notes")
    for line in spec_warnings(spec):
        print(line)
    for where, n, count in plain_language_report(spec):
        print(f"plain language: {where} has {n} code terms per 100 words (aim for 5 or fewer; "
              f"say it in everyday words and let the node link reach the code)")
    for line in code_report(spec, by_id, excerpts):
        print(line)
    print("map: " + map_line(page["map"]))
    print("coverage: " + coverage_line(coverage) + " (accounting, not correctness)")
    if unexplained:
        print("unexplained hunks (assign them to a chapter or bulk group, or the page shows them in red):")
        for u in unexplained:
            print(f"  {u}")
    failed = False
    if a.check or a.shot:
        failed = check_page(out, a.shot, browser, [ch["id"] for ch in spec["chapters"]])
    if failed:
        sys.exit(2)
    if not a.no_open:
        opener = shutil.which("xdg-open") or shutil.which("open")
        if opener:
            subprocess.Popen([opener, str(out / "index.html")], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)


BROWSER_NAMES = ("chromium", "chromium-browser", "google-chrome-stable", "google-chrome", "brave", "brave-browser",
                 "microsoft-edge")
# Where macOS keeps them: an app bundle is never on PATH.
MAC_BROWSERS = ("Google Chrome.app/Contents/MacOS/Google Chrome", "Chromium.app/Contents/MacOS/Chromium",
                "Brave Browser.app/Contents/MacOS/Brave Browser", "Microsoft Edge.app/Contents/MacOS/Microsoft Edge")
NO_BROWSER = ("check: NOT VERIFIED — no Chromium-based browser found on PATH or in /Applications; "
              "pass --browser PATH or set WB_BROWSER")


def find_browser(explicit=None):
    """A Chromium-based browser: the one named (--browser, then WB_BROWSER),
    else one on PATH, else an installed macOS app."""
    for given in (explicit, os.environ.get("WB_BROWSER")):
        if given:
            return shutil.which(given) or (given if os.access(given, os.X_OK) else None)
    for b in BROWSER_NAMES:
        if shutil.which(b):
            return shutil.which(b)
    for root in (Path("/Applications"), Path.home() / "Applications"):
        for app in MAC_BROWSERS:
            if os.access(root / app, os.X_OK):
                return str(root / app)
    return None


MAP_NAMES = {"logic": "product code", "tests": "tests", "docs": "docs", "build": "build and CI",
             "bulk": "copied or generated", "noise": "formatting only"}


def map_line(areas):
    """Changed lines per role, as the first screen states them, with the
    largest files counted as product code: the author checks these."""
    files = [f for area in areas for f in area["files"]]
    sums = {k: sum(f["lines"] for f in files if f["role"] == k) for k in MAP_NAMES}
    logic = sorted((f for f in files if f["role"] == "logic"), key=lambda f: -f["lines"])[:6]
    return (" · ".join(f"{MAP_NAMES[k]} {n}" for k, n in sums.items() if n)
            + ("; product code is " + ", ".join(f"{f['path']} {f['lines']}" for f in logic)
               + "; move a file the path rules got wrong with \"roles\"" if logic else ""))


def coverage_line(c):
    """Every hunk is mapped to one owner; how closely it was read is said apart."""
    depth = [f"{c[k]} {k}" for k in ("read", "sampled", "reference", "mechanical") if c.get(k)]
    return (f"{c['total']} hunks, each counted once: " + (", ".join(depth) or "none mapped")
            + f"; {c['noise']} structurally unchanged, {c['unexplained']} unexplained")


PR_RECORD = "## Verification (generated)"


def evidence_summary(evidence):
    """The recorded checks in one line, counted as the first screen counts
    them: passed for this page, passed earlier, each check that did not pass
    by name, and readings apart."""
    group = {id(e): evidence_group(e) for e in evidence}
    passed = [e for e in evidence if group[id(e)] != "inspection" and e.get("status") == "passed"]
    fresh = sum(1 for e in passed if group[id(e)] in ("run", "manual"))
    parts = []
    if fresh:
        parts.append(f"{fresh} passed for this page")
    if len(passed) - fresh:
        parts.append(f"{len(passed) - fresh} passed earlier")
    for status in ("failed", "blocked", "skipped"):
        rows = [e for e in evidence if group[id(e)] != "inspection" and e.get("status") == status]
        if rows:
            names = "; ".join(inline(e.get("label") or e["command"]) for e in rows[:NAMED_GAPS])
            parts.append(f"{len(rows)} {status} ({names}{'; …' if len(rows) > NAMED_GAPS else ''})")
    read = sum(1 for e in evidence if group[id(e)] == "inspection")
    if read:
        parts.append(f"{read} read, not run")
    return ", ".join(parts) or "none"


def pr_description(spec, pins, meta=None):
    """The PR description: a first line and a last section that render alone
    writes, from the same records the page shows, with the author's text
    between them exactly as written.

    The author's text is never searched for a verification section of its
    own. Whatever it says about testing, in whatever words, the description
    opens with the count of the recorded checks and names the generated
    section as the record, so the generated rows are what a reader is told to
    go by. The review route (each action once, in order) and that section
    close it. Raw commands are quoted; hand-run scenarios and readings are
    prose."""
    merged = bool((meta or {}).get("merged"))
    verdict, route = spec["verdict"], review_route(pins)
    out = [f"> **Checks recorded for this change:** {evidence_summary(verdict['evidence'])}. The record is "
           f"\"{PR_RECORD[3:]}\" at the end, written by the review tool from its recorded results; "
           "anything else said here about testing is the author's own summary.",
           spec["pr_description"].strip()]
    for when, title in (("before merge", "To check" if merged else "Before merging"),
                        ("after merge", "Rollout" if merged else "After merging")):
        rows = [p for p in route if p.get("when", "before merge") == when]
        if rows:
            out.append(f"## {title}\n\n" + "\n".join(f"- **{inline(p['do']).rstrip('.')}.** {inline(p['text'])}" for p in rows))
    parts = [PR_RECORD, "Written by the review tool from the checks recorded for this change, not by the author."
             + (f" {inline(verdict['scope'])}" if verdict.get("scope") else "")]
    for group, title in EVIDENCE_GROUPS.items():
        rows = [e for e in verdict["evidence"] if evidence_group(e) == group]
        if not rows:
            continue
        lines = [f"**{title}**", ""]
        for e in rows:
            what = code_span(e["command"]) if e.get("kind", "run") in ("run", "ci") else inline(e["command"]).rstrip(".") + "."
            head = "" if group == "inspection" else f"{e['status']}: "
            sep = ":" if what.endswith("`") else ""
            lines.append(f"- {head}{what}{sep} {inline(e['result'])}" + (f" ({inline(e['reused'])})" if e.get("reused") else ""))
        parts.append("\n".join(lines))
    parts.append(f"**Not verified:** {inline(verdict['unverified'])}")
    return "\n\n".join(out + parts) + "\n"


# The window every check and shot uses: the 30-second view must fit this one screen.
SCREEN = (1440, 900)
SHOTS = (("screenshot.png", 1, 900), ("screenshot-deep.png", 2, None), ("screenshot-drawer.png", 2, 900))
# A chapter is one picture with its caption and pins: they are read together, so they share a screen.
PICTURE_SHARE = 0.62  # of the window height a chapter's picture may take
MAX_SHOT = 16000  # px; taller pages are cut here, and the check says so


def page_status(base, url):
    """Load the page headlessly and read the status it records about itself."""
    r = None
    for _ in range(2):  # one retry: CDN fetches occasionally fail in headless runs
        r = subprocess.run(base + [f"--window-size={SCREEN[0]},{SCREEN[1]}", "--dump-dom", url],
                           capture_output=True, text=True, timeout=180)
        if "not loaded" not in r.stdout:
            break
    m = re.search(r'<script type="application/json" id="wb-status">(.*?)</script>', r.stdout, re.S)
    return json.loads(m.group(1)) if m else None


def check_page(out, shot, browser=None, chapters=()):
    """Render the page headlessly at both zoom levels; report the errors the
    page recorded about itself: failed diagrams, labels it could not find,
    labels too small to read or drawn over each other, status colours that
    reached no node, and a 30-second view taller than one screen; and warn
    about a chapter picture too tall to share a screen with its pins. With
    shot, also save the three page screenshots and one per chapter. Returns
    True on failure."""
    b = browser or find_browser()
    if not b:
        print(NO_BROWSER)
        return True
    page = (out / "index.html").as_uri()
    with tempfile.TemporaryDirectory() as prof:
        base = [b, "--headless=new", "--disable-gpu", f"--user-data-dir={prof}",
                "--virtual-time-budget=25000", "--hide-scrollbars"]
        deep = page_status(base, page + "#expand")        # every diagram, every code card
        glance = page_status(base, page + "#zoom=1")      # the first screen as it opens
        errors = None
        if deep and glance:
            errors = list(deep["errors"]) + [e for e in glance["errors"] if e not in deep["errors"]]
            if glance.get("height", 0) > SCREEN[1] + 2:
                errors.append(f"the 30-second view is {glance['height']} px tall on a {SCREEN[1]} px screen; "
                              "shorten the tagline or the top pins, or simplify the picture")
        plain = page_status(base, page + "#zoom=2") if shot and deep else None
        if shot:
            height = min(max((plain or {}).get("height") or 7000, SCREEN[1]), MAX_SHOT)
            for name, zoom, h in SHOTS:
                frag = f"#zoom={zoom}" + ("&spot=first&shot" if "drawer" in name else "")
                subprocess.run(base + [f"--window-size={SCREEN[0]},{h or height}", f"--screenshot={out / name}",
                                       page + frag], capture_output=True, text=True, timeout=180)
                print(f"screenshot: {out / name}")
            # One screen per chapter, so each can be read at desk scale without cutting up the long image.
            # Taken once the check passes: while it fails, the errors below are what to fix first.
            for cid in () if errors or errors is None else chapters:
                name = f"screenshot-ch-{slug(cid)}.png"
                subprocess.run(base + [f"--window-size={SCREEN[0]},{SCREEN[1]}", f"--screenshot={out / name}",
                                       page + f"#ch-{urllib.parse.quote(cid)}&zoom=2&shot"], capture_output=True, text=True, timeout=180)
            if chapters and not errors and errors is not None:
                print(f"screenshot: {out}/screenshot-ch-<id>.png, one per chapter ({len(chapters)})")
            elif chapters:
                print("screenshot: chapter shots wait until the check passes")
    if errors is None:
        print("check: page did not finish rendering (CDN unreachable or script error)")
        return True
    labels = [l for st in (glance, deep) for l in st.get("labels", [])]
    sizes = sorted({round(l["px"], 1) for l in labels if not l.get("pair")})
    pair = sorted({round(l["px"], 1) for l in labels if l.get("pair")})
    print(f"check: {deep['diagrams']} diagram(s) rendered, {len(errors)} error(s)"
          + (f"; diagram labels {sizes[0]}-{sizes[-1]} px" if sizes else "")
          + (f"; Before/After pair {pair[0]}-{pair[-1]} px, read with Enlarge" if pair else ""))
    for e in errors:
        print(f"  {e}")
    for pic in deep.get("pictures", []):
        if pic["px"] > pic["max"] + 2:
            print(f"check: warning: chapter picture {pic['title']!r} is {round(pic['px'])} px tall (max {round(pic['max'])}, "
                  f"{round(PICTURE_SHARE * 100)}% of the {round(pic['max'] / PICTURE_SHARE)} px window), so it cannot be seen with its pins; "
                  "use LR for a short chain, fewer nodes, or a table")
    return bool(errors)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--repo", default=".")
    c.add_argument("--base")
    c.add_argument("--head")
    c.add_argument("--worktree", action="store_true", help="diff merge-base against uncommitted working tree")
    c.add_argument("--out")
    c.add_argument("--replace", action="store_true",
                   help="write over an output folder that holds the page for a different comparison")
    c.add_argument("--pr", type=int, help="the pull request this range is, when its number is not in the head commit's subject")
    r = sub.add_parser("render")
    r.add_argument("--out")
    r.add_argument("--no-open", action="store_true")
    r.add_argument("--check", action="store_true", help="verify diagrams render in headless Chromium")
    r.add_argument("--shot", action="store_true",
                   help="--check plus screenshot.png (30 s), screenshot-deep.png, screenshot-drawer.png "
                        "and one screenshot-ch-<id>.png per chapter")
    r.add_argument("--browser", help="Chromium-based browser to check with (default: WB_BROWSER, PATH, then /Applications)")
    a = p.parse_args()
    {"collect": cmd_collect, "render": cmd_render}[a.cmd](a)


if __name__ == "__main__":
    main()
