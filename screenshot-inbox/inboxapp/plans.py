"""Plans: a plan, or any markdown doc, the user reviews in the inbox before
the agent goes on. Its versions, the user's notes and decision, the picture
drawn from its whiteboard block, the edit guard and the plan-mode hook; the
page's routes, and the `plan`, `plan-guard` and `plan-hook` commands."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .util import (
    ID_RE,
    MAX_FIELD,
    UserError,
    _HTTPError,
    _quote,
    ago,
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


# The fields of a plan spec that hold a list or an object, per part of it.
# Any other field is a single value.
SPEC_SHAPES = {
    "spec": {"architecture": dict, "steps": list, "files": list},
    "architecture": {"before": dict, "after": dict},
    "diagram": {"notes": dict, "code": dict, "pins": list},
    "step": {"diagram": dict, "touches": list, "pins": list},
    "pin": {"options": list},
    "file": {"symbols": dict},
}


def _well_shaped(spec: dict, warnings: list[str]) -> dict:
    """The spec without the fields that have the wrong type, each named in a
    warning, so that nothing reading a spec has to check types again."""
    def clean(where: str, part: str, obj: dict) -> dict:
        out = {}
        for k, v in obj.items():
            want = SPEC_SHAPES[part].get(k)
            if v is not None and (not isinstance(v, want) if want else isinstance(v, (list, dict))):
                kind = {list: "a list", dict: "an object"}.get(want, "a single value")
                warnings.append(f"{where}: {k} must be {kind}; it is ignored")
            else:
                out[k] = v
        return out

    def items(where: str, part: str, values) -> list:
        return [clean(f"{where} {i}", part, v) if isinstance(v, dict) else v for i, v in enumerate(values, 1)]

    def diagram(where: str, d: dict) -> dict:
        d = clean(where, "diagram", d)
        if d.get("pins"):
            d["pins"] = items(f"{where} pin", "pin", d["pins"])
        return d

    spec = clean("The whiteboard block", "spec", spec)
    if spec.get("architecture"):
        arch = spec["architecture"] = clean("architecture", "architecture", spec["architecture"])
        for key in ("before", "after"):
            if arch.get(key):
                arch[key] = diagram(key, arch[key])
    if spec.get("files"):
        spec["files"] = items("file", "file", spec["files"])
    if spec.get("steps"):
        spec["steps"] = items("step", "step", spec["steps"])
        for i, step in enumerate(spec["steps"], 1):
            if isinstance(step, dict):
                if step.get("diagram"):
                    step["diagram"] = diagram(f"step {i} diagram", step["diagram"])
                if step.get("pins"):
                    step["pins"] = items(f"step {i} pin", "pin", step["pins"])
    return spec


def plan_spec(text: str) -> tuple[dict | None, list[str]]:
    """The plan's whiteboard block parsed, and what is wrong with it. Checks
    nothing outside the text, so the page can run it on every read."""
    body, src = plan_split(text)
    if src is None:
        return None, []
    try:
        spec = json.loads(src)
        # Python also reads NaN, 1e999 and lone surrogates, which no response can carry.
        json.dumps(spec, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError) as e:
        return None, [f"The whiteboard block is not valid JSON ({e}); the plan shows as text only."]
    if not isinstance(spec, dict):
        return None, ["The whiteboard block must be a JSON object; the plan shows as text only."]
    warnings: list[str] = []
    spec = _well_shaped(spec, warnings)
    after = (spec.get("architecture") or {}).get("after") or {}
    if not str(after.get("mermaid") or "").strip():
        return None, ["The whiteboard block has no architecture.after diagram; the plan shows as text only.", *warnings][:MAX_SPEC_WARNINGS]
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
        self._skipped: dict[Path, int] = {}  # plans that summaries() could not list, by mtime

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
            mtime = self._cache[folder][0]
            try:
                item = self.summary(folder, plan)
            except Exception as e:  # one bad plan must not take the whole inbox down
                if self._skipped.get(folder) != mtime:  # say so once, not on every poll
                    self._skipped[folder] = mtime
                    print(f"  {folder.name} is not listed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
                continue
            yield folder, mtime, item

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


# ------------------------------------------------------- server and commands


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
        items = sorted((i for _, _, i in plans.summaries()), key=lambda i: i["t"], reverse=True)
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
