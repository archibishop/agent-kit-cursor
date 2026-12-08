#!/usr/bin/env python3
"""Context store: fast codebase lookups and path-scoped lessons. Stdlib only.

Usage:
  ctx.py [--root DIR] [--state-dir DIR] index
  ctx.py [--root DIR] [--state-dir DIR] lookup TERM [TERM...] [--limit N]
  ctx.py [--root DIR] [--state-dir DIR] map PATH [PATH...]
  ctx.py [--root DIR] [--state-dir DIR] lessons add --paths GLOB [GLOB...] --text TEXT [--source S]
  ctx.py [--root DIR] [--state-dir DIR] lessons for PATH [PATH...]
  ctx.py [--root DIR] [--state-dir DIR] lessons list [--since YYYY-MM-DD]

`--state-dir` stores ctx.db and lessons.jsonl outside the repo (local mode).

`lookup` and `map` print plan-ready entries (see templates/plan.md, "Context").
"""
import argparse
import ast
import datetime
import fnmatch
import json
import os
import re
import sqlite3
import subprocess
import sys

KIT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIGRATIONS = os.path.join(KIT, "context", "migrations")
STATE_DIR = ".agent-kit"
LESSONS_FILE = os.path.join("docs", "lessons.jsonl")
MAX_FILE_BYTES = 200_000
MAX_SIGNATURES = 12
TEXT_SUFFIXES = {
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".go", ".rs", ".java", ".kt",
    ".rb", ".php", ".c", ".h", ".cc", ".cpp", ".cs", ".swift", ".sh", ".sql",
    ".md", ".yml", ".yaml", ".toml", ".json",
}
SKIP_NAMES = {"package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "uv.lock"}

SIGNATURE_PATTERNS = {
    ".js": r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\*?\s+\w+[^{]*|class\s+\w+[^{]*|const\s+\w+\s*=\s*(?:async\s*)?\([^)]*\)\s*=>)",
    ".go": r"^(?:func\s+(?:\([^)]*\)\s*)?\w+[^{]*|type\s+\w+\s+(?:struct|interface))",
    ".rs": r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:fn\s+\w+[^{]*|struct\s+\w+|enum\s+\w+|trait\s+\w+)",
    ".java": r"^\s*(?:public|protected)\s+(?:static\s+)?(?:class|interface|enum|[\w<>\[\]]+\s+\w+\s*\()[^{;]*",
    ".rb": r"^\s*(?:def\s+\w+[^\n]*|class\s+\w+[^\n]*|module\s+\w+)",
    ".sh": r"^\s*(?:function\s+\w+|\w+\s*\(\)\s*\{)",
}
for _ext in (".jsx", ".ts", ".tsx", ".mjs"):
    SIGNATURE_PATTERNS[_ext] = SIGNATURE_PATTERNS[".js"]
SIGNATURE_PATTERNS[".kt"] = SIGNATURE_PATTERNS[".java"]


def connect(root, state_dir=None):
    state = state_dir or os.path.join(root, STATE_DIR)
    os.makedirs(state, exist_ok=True)
    conn = sqlite3.connect(os.path.join(state, "ctx.db"))
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY)"
    )
    applied = {r["name"] for r in conn.execute("SELECT name FROM schema_migrations")}
    for name in sorted(os.listdir(MIGRATIONS)):
        if name.endswith(".sql") and name not in applied:
            with open(os.path.join(MIGRATIONS, name)) as fh:
                conn.executescript(fh.read())
            conn.execute("INSERT INTO schema_migrations(name) VALUES (?)", (name,))
            conn.commit()
    return conn


def list_files(root):
    try:
        out = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
            cwd=root, capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        return sorted({p for p in out if os.path.isfile(os.path.join(root, p))})
    except (subprocess.CalledProcessError, FileNotFoundError):
        found = []
        for dirpath, dirnames, files in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in {".git", STATE_DIR, "node_modules", "__pycache__", ".venv"}]
            for name in files:
                found.append(os.path.relpath(os.path.join(dirpath, name), root))
        return sorted(found)


def first_line(text, limit=120):
    for line in text.strip().splitlines():
        line = line.strip()
        if line:
            return line[:limit]
    return ""


def summarize_python(source):
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return "", []
    summary = first_line(ast.get_docstring(tree) or "")
    sigs = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            sigs.append(_func_sig(node))
        elif isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases)
            sigs.append(f"class {node.name}({bases})" if bases else f"class {node.name}")
            for child in node.body:
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and not child.name.startswith("_"):
                    sigs.append("  " + _func_sig(child))
    return summary, sigs


def _func_sig(node):
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    ret = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{prefix} {node.name}({ast.unparse(node.args)}){ret}"


def summarize_generic(path, source):
    suffix = os.path.splitext(path)[1]
    if suffix == ".md":
        for line in source.splitlines():
            if line.startswith("#"):
                return line.lstrip("# ").strip()[:120], []
        return first_line(source), []
    summary = ""
    for line in source.splitlines()[:15]:
        stripped = line.strip().lstrip("/#*-! ").strip()
        if stripped and (line.strip().startswith(("//", "#", "/*", "*", "--"))):
            if stripped.startswith(("eslint", "@ts-", "use strict", "!/")):
                continue
            summary = stripped[:120]
            break
    sigs = []
    pattern = SIGNATURE_PATTERNS.get(suffix)
    if pattern:
        rx = re.compile(pattern)
        for line in source.splitlines():
            m = rx.match(line)
            if m:
                sigs.append(re.sub(r"\s+", " ", m.group(0)).strip().rstrip("{").strip())
    return summary, sigs


def summarize(path, source):
    if path.endswith(".py"):
        summary, sigs = summarize_python(source)
    else:
        summary, sigs = summarize_generic(path, source)
    if not summary:
        summary = first_line(source) if path.endswith(".md") else ""
    return summary, sigs[:MAX_SIGNATURES]


def index(root, state_dir=None):
    conn = connect(root, state_dir)
    existing = {r["path"]: (r["size"], r["mtime_ns"]) for r in conn.execute("SELECT path,size,mtime_ns FROM files")}
    seen = set()
    updated = 0
    for path in list_files(root):
        name = os.path.basename(path)
        if name in SKIP_NAMES or os.path.splitext(path)[1] not in TEXT_SUFFIXES:
            continue
        full = os.path.join(root, path)
        st = os.stat(full)
        if st.st_size > MAX_FILE_BYTES:
            continue
        seen.add(path)
        if existing.get(path) == (st.st_size, st.st_mtime_ns):
            continue
        with open(full, errors="ignore") as fh:
            source = fh.read()
        summary, sigs = summarize(path, source)
        conn.execute(
            "INSERT OR REPLACE INTO files(path,lang,summary,signatures,size,mtime_ns) VALUES (?,?,?,?,?,?)",
            (path, os.path.splitext(path)[1].lstrip("."), summary, "\n".join(sigs), st.st_size, st.st_mtime_ns),
        )
        updated += 1
    removed = [p for p in existing if p not in seen]
    for path in removed:
        conn.execute("DELETE FROM files WHERE path=?", (path,))
    conn.commit()
    conn.close()
    return {"indexed": len(seen), "updated": updated, "removed": len(removed)}


def db_path(root, state_dir=None):
    base = state_dir or os.path.join(root, STATE_DIR)
    return os.path.join(base, "ctx.db")


def ensure_index(root, state_dir=None):
    if not os.path.exists(db_path(root, state_dir)):
        index(root, state_dir=state_dir)


def format_entry(row):
    lines = [f'- {row["path"]} — "{row["summary"]}"' if row["summary"] else f'- {row["path"]}']
    for sig in row["signatures"].splitlines():
        lines.append("  " + sig)
    return "\n".join(lines)


def score(row, terms):
    path = row["path"].lower()
    base = os.path.basename(path)
    summary = row["summary"].lower()
    sigs = row["signatures"].lower()
    total = 0
    for term in terms:
        t = term.lower()
        if t in base:
            total += 5
        elif t in path:
            total += 3
        if t in sigs:
            total += 3
        if t in summary:
            total += 2
    return total


def lookup(root, terms, limit=8, state_dir=None):
    ensure_index(root, state_dir)
    conn = connect(root, state_dir)
    rows = conn.execute("SELECT * FROM files").fetchall()
    conn.close()
    scored = [(score(r, terms), r) for r in rows]
    scored = [s for s in scored if s[0] > 0]
    scored.sort(key=lambda s: (-s[0], s[1]["path"]))
    return [r for _, r in scored[:limit]]


def map_paths(root, paths, state_dir=None):
    ensure_index(root, state_dir)
    conn = connect(root, state_dir)
    rows = []
    for path in paths:
        row = conn.execute("SELECT * FROM files WHERE path=?", (path,)).fetchone()
        if row:
            rows.append(row)
    conn.close()
    return rows


def lessons_path(root, state_dir=None):
    if state_dir:
        return os.path.join(state_dir, "lessons.jsonl")
    return os.path.join(root, LESSONS_FILE)


def read_lessons(root, state_dir=None):
    path = lessons_path(root, state_dir)
    if not os.path.exists(path):
        return []
    out = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def add_lesson(root, paths, text, source="manual", now=None, state_dir=None):
    text = text.strip()
    for existing in read_lessons(root, state_dir):
        if existing["text"] == text and sorted(existing["paths"]) == sorted(paths):
            return False
    entry = {
        "ts": (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "paths": list(paths),
        "text": text,
        "source": source,
    }
    path = lessons_path(root, state_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return True


def lessons_for(root, paths, state_dir=None):
    matched = []
    for lesson in read_lessons(root, state_dir):
        if any(fnmatch.fnmatch(p, g) or p == g or (g.endswith("/") and p.startswith(g))
               for p in paths for g in lesson["paths"]):
            if lesson["text"] not in matched:
                matched.append(lesson["text"])
    return matched


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=".")
    ap.add_argument("--state-dir", help="directory for ctx.db and lessons.jsonl, outside the repo in local mode")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("index")
    lk = sub.add_parser("lookup")
    lk.add_argument("terms", nargs="+")
    lk.add_argument("--limit", type=int, default=8)
    mp = sub.add_parser("map")
    mp.add_argument("paths", nargs="+")
    ls = sub.add_parser("lessons")
    lsub = ls.add_subparsers(dest="lcmd", required=True)
    la = lsub.add_parser("add")
    la.add_argument("--paths", nargs="+", required=True)
    la.add_argument("--text", required=True)
    la.add_argument("--source", default="manual")
    lf = lsub.add_parser("for")
    lf.add_argument("paths", nargs="+")
    ll = lsub.add_parser("list")
    ll.add_argument("--since")
    args = ap.parse_args(argv)
    root = os.path.abspath(args.root)
    state_dir = os.path.abspath(args.state_dir) if args.state_dir else None

    if args.cmd == "index":
        r = index(root, state_dir=state_dir)
        print(f"indexed {r['indexed']} files ({r['updated']} updated, {r['removed']} removed)")
    elif args.cmd == "lookup":
        for row in lookup(root, args.terms, args.limit, state_dir=state_dir):
            print(format_entry(row))
    elif args.cmd == "map":
        for row in map_paths(root, args.paths, state_dir=state_dir):
            print(format_entry(row))
    elif args.lcmd == "add":
        added = add_lesson(root, args.paths, args.text, args.source, state_dir=state_dir)
        print("added" if added else "duplicate, skipped")
    elif args.lcmd == "for":
        for text in lessons_for(root, args.paths, state_dir=state_dir):
            print(f"- {text}")
    else:
        for lesson in read_lessons(root, state_dir=state_dir):
            if not args.since or lesson["ts"][:10] >= args.since:
                print(f"{lesson['ts'][:10]}  {', '.join(lesson['paths'])}: {lesson['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
