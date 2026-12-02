"""Read trail: what each agent session loaded, was handed, and opened.

PRD slice 1 (HELICON-PRD-INDEX-2026-11-24, measures M2 and M3). Reads Claude
Code transcripts (~/.claude/projects/**/*.jsonl) and Codex sessions
(~/.codex/sessions/**/*.jsonl) after the fact. No model, no network. The store
keeps page paths, timestamps and counts. It never keeps message text.

Three things per session:
  loaded  rule files and hook injections the harness put in context
  handed  pages Helicon gave the agent: `helicon ask` safe-context ids
          (resolved to their source page), Helicon MCP results, and the
          prompt hook's "the page for this prompt". Pages another hook named
          (the playbook router) are kept apart as origin "router".
  opened  pages the agent read: Claude Read, Codex parsed reads, and shell
          reads (cat, head, tail, sed, nl, less, more, bat).

A handed page counts as USED when the same session opens it, or cites its
path, after it was handed. Opened before handed does not count.
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
import time
from dataclasses import dataclass, field

# ---------------------------------------------------------------- pages


@dataclass
class Roots:
    home: str
    vaults: list = field(default_factory=list)
    memory: str = ""


def default_roots() -> Roots:
    """The operator's own roots, found on the machine and never named here.

    Vaults: HELICON_VAULTS (paths joined by the OS path separator), else every
    Obsidian vault in iCloud plus a local mirror when one exists. Memory: the
    Claude Code memory folder of the home directory, whose name Claude Code
    derives from the home path."""
    home = os.path.expanduser("~")
    listed = os.environ.get("HELICON_VAULTS")
    if listed:
        vaults = [os.path.expanduser(v) for v in listed.split(os.pathsep) if v]
    else:
        icloud = os.path.join(home, "Library/Mobile Documents/iCloud~md~obsidian/Documents")
        vaults = sorted(glob.glob(os.path.join(icloud, "*", "")))
        vaults = [v.rstrip("/") for v in vaults]
        vaults.append(os.path.join(home, "CODE/vault-mirror/vault"))
    project = "-" + home.strip("/").replace("/", "-")
    return Roots(
        home=home,
        vaults=vaults,
        memory=os.path.join(home, ".claude/projects", project, "memory"),
    )


_LINE_SUFFIX = re.compile(r":\d+(?::\d+)?$")


def page_key(path: str, roots: Roots, cwd: str = "") -> str | None:
    """One name per page: vault/<rel>, memory/<rel>, ~/<rel>, or absolute."""
    if not path or not isinstance(path, str):
        return None
    p = _LINE_SUFFIX.sub("", path.strip().strip("`'\""))
    if p.startswith("file://"):
        p = p[7:]
    if p.startswith("~"):
        p = roots.home + p[1:]
    if not p.startswith("/"):
        if not cwd:
            return None
        p = os.path.join(cwd, p)
    p = os.path.normpath(p)
    for v in roots.vaults:
        if p.startswith(v.rstrip("/") + "/"):
            return "vault/" + p[len(v.rstrip("/")) + 1:]
    if roots.memory and p.startswith(roots.memory.rstrip("/") + "/"):
        return "memory/" + p[len(roots.memory.rstrip("/")) + 1:]
    if p.startswith(roots.home.rstrip("/") + "/"):
        return "~/" + p[len(roots.home.rstrip("/")) + 1:]
    return p


_CAREER = re.compile(
    r"career|job.?hunt|\bjobs?/|resume|\bcvs?\b|cv.?forge|cover.?letter|interview|"
    r"recruit|applications?/|levels.?fyi", re.I)


def hidden(page: str) -> str | None:
    """'private' (journal, finance, wallet and the store's privacy pattern),
    'career', or None. Hidden pages never appear by name in a report."""
    from helicon.cockpit import PRIVATE_RX
    if PRIVATE_RX.search(page or ""):
        return "private"
    if _CAREER.search(page or ""):
        return "career"
    return None


# ---------------------------------------------------------------- parsing

_HELICON_CALL = re.compile(r"(?:^|[\s;&|(])helicon\s+[a-z]")
_SAFE_ID = re.compile(r"✓ \[([^\]\s]+)\]")
_HOOK_PAGE = re.compile(r"## Helicon: the (?:page|ruling) for this prompt\n[^\n]*?,\s*(\S+)\s*$", re.M)
_HOOK_RULING = re.compile(
    r"## Helicon: the current ruling for this prompt\n\S+: (.+?)\nsource:", re.S)
_READ_FIRST = re.compile(r"READ FIRST \([^)]*\):\s*(.+?)\s*$", re.M)
_CONTENTS_OF = re.compile(r"Contents of (/[^\n]+?):\s*$", re.M)
_READ_VERBS = {"cat", "head", "tail", "sed", "nl", "less", "more", "bat"}
_SED_SCRIPT = re.compile(r"^(?:[\d,$]+[pd]|s[^\w\s].*|/.*/[pd]?|\d+q)$", re.S)
_PATHISH = re.compile(r"/|\.[A-Za-z0-9]{1,6}$")


def _new(sid, source, path):
    return {"id": sid, "source": source, "file": path, "start": None, "end": None,
            "loaded": set(), "opened": {}, "handed": [], "nonpage_handed": 0,
            "_opens": {}, "_hands": {}, "_texts": [], "_rulings": {}}


def _ts(s, ts):
    if not ts:
        return
    if s["start"] is None or ts < s["start"]:
        s["start"] = ts
    if s["end"] is None or ts > s["end"]:
        s["end"] = ts


def _open(s, page, ts):
    if page:
        s["_opens"].setdefault(page, []).append(ts or "")


def _hand(s, page, ts, origin, cid=""):
    if not page:
        return
    cur = s["_hands"].get(page)
    if cur is None or (ts or "") < cur[0]:
        s["_hands"][page] = (ts or "", origin if cur is None else cur[1], cid or (cur[2] if cur else ""))


def shell_reads(cmd: str, cwd: str) -> list[str]:
    """Paths a shell command reads with a plain read verb. Redirect targets
    and heredoc bodies are writes and are skipped."""
    out = []
    cmd = cmd.split("<<", 1)[0] if "<<" in cmd else cmd
    for seg in re.split(r"&&|\|\||;|\||\n", cmd):
        try:
            toks = shlex.split(seg, posix=True)
        except ValueError:
            toks = seg.split()
        if not toks:
            continue
        if toks[0] == "cd" and len(toks) > 1:
            t = os.path.expanduser(toks[1])
            cwd = t if t.startswith("/") else os.path.normpath(os.path.join(cwd or "/", t))
            continue
        while toks and (toks[0] in ("nice", "timeout", "sudo", "command") or toks[0].startswith("-")
                        or toks[0].isdigit() or "=" in toks[0]):
            toks = toks[1:]
        if not toks or os.path.basename(toks[0]) not in _READ_VERBS:
            continue
        verb, args = os.path.basename(toks[0]), toks[1:]
        script_done = verb != "sed"
        skip_next = False
        for a in args:
            if skip_next:
                skip_next = False
                continue
            if verb == "sed" and a in ("-e", "--expression"):
                skip_next = script_done = True
                continue
            if re.match(r"^(?:\d|&)?[<>]", a):
                break  # a redirect: what follows is a write or a feed
            if a.startswith("/dev/"):
                continue
            if a.startswith("-") or a.isdigit():
                continue
            if not script_done:
                script_done = True
                if _SED_SCRIPT.match(a) or not _PATHISH.search(a):
                    continue
            if _PATHISH.search(a):
                out.append((a, cwd))
    return out


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(_text_of(c.get("text", "") if isinstance(c, dict) else c) for c in content)
    if isinstance(content, dict):
        return _text_of(content.get("text") or content.get("content") or "")
    return ""


def _helicon_output(s, text, ts, roots, cube_path):
    for cid in dict.fromkeys(_SAFE_ID.findall(text)):
        p = cube_path(cid)
        if p:
            _hand(s, page_key(p, roots), ts, "helicon", cid)
        else:
            s["nonpage_handed"] += 1
    for p in _HOOK_PAGE.findall(text):
        _hand(s, page_key(p, roots), ts, "helicon")
    # A handed ruling is one dated decision, not a page. It is filed under its
    # own origin so that M2 can be read for rulings and for pages apart.
    for body in _HOOK_RULING.findall(text):
        key = "ruling/" + hashlib.sha1(body.encode("utf-8")).hexdigest()[:12]
        s["_rulings"][key] = body
        _hand(s, key, ts, "ruling")


def _quotes(body: str, text: str, span: int = 5) -> bool:
    """True when `text` repeats any run of `span` words of `body`. A ruling is
    used when the agent says it back: five words in a row is not chance."""
    words = re.findall(r"[a-z0-9']+", body.lower())
    if len(words) < span:
        return False
    flat = " ".join(re.findall(r"[a-z0-9']+", text.lower()))
    return any(" ".join(words[i:i + span]) in flat
               for i in range(len(words) - span + 1))


def _finish(s, roots):
    for page, opens in s["_opens"].items():
        s["opened"][page] = min(opens)
    for page, (ts, origin, cid) in s["_hands"].items():
        tail = "/".join(page.split("/")[-2:])
        used = any(o >= ts for o in s["_opens"].get(page, []))
        if origin == "ruling":
            body = s["_rulings"].get(page, "")
            used = any(t > ts and _quotes(body, txt) for t, txt in s["_texts"])
        elif not used:
            # A cited path, or the cube id itself, after the hand counts.
            used = any(t > ts and (tail in txt or (cid and cid in txt)) for t, txt in s["_texts"])
        s["handed"].append({"page": page, "origin": origin, "ts": ts, "used": used})
    for k in ("_opens", "_hands", "_texts", "_rulings"):
        del s[k]
    return s


def _hook_text(att) -> str:
    return _text_of(att.get("content")) + "\n" + _text_of(att.get("stdout") or "")


def parse_claude(path, roots: Roots, cube_path) -> dict:
    path = str(path)
    s = _new(os.path.splitext(os.path.basename(path))[0], "claude", path)
    pending = {}
    with open(path, errors="ignore") as f:
        for line in f:
            if '"type":"assistant"' in line or '"type": "assistant"' in line:
                want = "assistant"
            elif '"type":"attachment"' in line or '"type": "attachment"' in line:
                want = "attachment"
            elif pending and '"tool_result"' in line and any(i in line for i in pending):
                want = "user"
            else:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            kind = {"assistant": "a", "attachment": "t", "user": "u"}.get(d.get("type"))
            if kind is None or (kind == "u" and not pending):
                continue
            ts, cwd = d.get("timestamp") or "", d.get("cwd") or ""
            _ts(s, ts)
            if kind == "a":
                for b in (d.get("message") or {}).get("content") or []:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text":
                        s["_texts"].append((ts, b.get("text") or ""))
                    elif b.get("type") == "tool_use":
                        name, inp = b.get("name") or "", b.get("input") or {}
                        s["_texts"].append((ts, json.dumps(inp)))
                        if name == "Read":
                            _open(s, page_key(inp.get("file_path"), roots, cwd), ts)
                        elif name == "Bash":
                            c = inp.get("command") or ""
                            for a, wd in shell_reads(c, cwd):
                                _open(s, page_key(a, roots, wd), ts)
                            if _HELICON_CALL.search(c):
                                pending[b.get("id")] = 1
                        elif name.startswith("mcp__helicon"):
                            pending[b.get("id")] = 1
            elif kind == "u":
                for b in (d.get("message") or {}).get("content") or []:
                    if isinstance(b, dict) and b.get("tool_use_id") in pending:
                        pending.pop(b["tool_use_id"], None)
                        _helicon_output(s, _text_of(b.get("content")), ts, roots, cube_path)
            else:
                att = d.get("attachment") or {}
                t = att.get("type")
                if t == "instructions":
                    for fobj in att.get("files") or []:
                        k = page_key(fobj.get("path"), roots)
                        k and s["loaded"].add(k)
                elif t == "nested_memory":
                    k = page_key(att.get("path"), roots)
                    k and s["loaded"].add(k)
                elif t == "file":
                    k = page_key(att.get("filename"), roots)
                    k and s["loaded"].add(k)
                elif t and t.startswith("hook_"):
                    txt = _hook_text(att)
                    if "Helicon: the" in txt:
                        _helicon_output(s, txt, ts, roots, cube_path)
                    for p in _READ_FIRST.findall(txt):
                        _hand(s, page_key(p, roots), ts, "router")
                    for p in _CONTENTS_OF.findall(txt):
                        k = page_key(p, roots)
                        k and s["loaded"].add(k)
    return _finish(s, roots)


def parse_codex(path, roots: Roots, cube_path) -> dict:
    path = str(path)
    s = _new(os.path.splitext(os.path.basename(path))[0], "codex", path)
    cwd0 = ""
    with open(path, errors="ignore") as f:
        for line in f:
            if '"item_completed"' not in line and '"session_meta"' not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            ts, pl = d.get("timestamp") or "", d.get("payload") or {}
            _ts(s, ts)
            if d.get("type") == "session_meta":
                s["id"] = pl.get("id") or s["id"]
                cwd0 = pl.get("cwd") or ""
                s["loaded"].add("~/.codex/AGENTS.md")
                if cwd0 and os.path.exists(os.path.join(cwd0, "AGENTS.md")):
                    s["loaded"].add(page_key(os.path.join(cwd0, "AGENTS.md"), roots))
                continue
            if pl.get("type") != "item_completed":
                continue
            it = pl.get("item") or {}
            typ = it.get("type")
            if typ == "CommandExecution":
                argv = it.get("command") or []
                cmd = argv[-1] if isinstance(argv, list) and argv else str(argv)
                cwd = (it.get("cwd") or cwd0 or "").replace("file://", "")
                s["_texts"].append((ts, cmd))
                for a, wd in shell_reads(cmd, cwd):
                    _open(s, page_key(a, roots, wd), ts)
                for pc in it.get("parsed_cmd") or []:
                    if pc.get("type") == "read" and pc.get("path"):
                        _open(s, page_key(pc["path"], roots, cwd), ts)
                if _HELICON_CALL.search(cmd):
                    _helicon_output(s, it.get("aggregated_output") or "", ts, roots, cube_path)
            elif typ == "McpToolCall":
                if "helicon" in (it.get("server") or ""):
                    _helicon_output(s, _text_of((it.get("result") or {}).get("content")), ts, roots, cube_path)
                s["_texts"].append((ts, json.dumps(it.get("arguments") or {})))
            elif typ == "AgentMessage":
                s["_texts"].append((ts, _text_of(it.get("text") or it.get("content") or "")))
    return _finish(s, roots)


# ---------------------------------------------------------------- measures


def m2_share(sessions, origin="helicon") -> dict:
    hs = [h for s in sessions for h in s["handed"] if h["origin"] == origin]
    used = sum(1 for h in hs if h["used"])
    return {"used": used, "handed": len(hs),
            "share": round(used / len(hs), 3) if hs else None}


def unread(population, sessions) -> set:
    seen = set()
    for s in sessions:
        seen |= set(s["loaded"]) | set(s["opened"])
    return set(population) - seen


# ---------------------------------------------------------------- cubes


def cube_resolver(db_path="~/.helicon/helicon.db", roots: Roots | None = None):
    """cube id -> source page path, or None when the cube is not a page
    (transcript turns, commits, sessions)."""
    roots = roots or default_roots()
    conn = sqlite3.connect(f"file:{os.path.expanduser(db_path)}?mode=ro", uri=True)
    cache = {}

    def resolve(cid):
        if cid in cache:
            return cache[cid]
        row = conn.execute("SELECT source, source_ref FROM helicon_cubes WHERE id=?", (cid,)).fetchone()
        p = None
        if row:
            src, ref = row[0] or "", (row[1] or "").split("#", 1)[0]
            if src == "obsidian" and ref.endswith(".md"):
                p = os.path.join(roots.vaults[0], ref)
            elif src == "claude-code" and ref.startswith("memory_") and ref.endswith(".md"):
                p = os.path.join(roots.memory, ref[len("memory_"):])
            elif src == "skills":
                p = os.path.join(roots.home, ".claude", ref)
            elif ref.startswith("/") and ref.endswith(".md"):
                p = ref
        cache[cid] = p
        return p
    return resolve


# ---------------------------------------------------------------- population


_SKIP_DIRS = {".obsidian", ".trash", ".git", "Archive", "99 Archive", "archive", "node_modules"}


def population(roots: Roots | None = None, mirror="~/CODE/vault-mirror/vault") -> dict:
    """The pages that can be read: page key -> first-seen epoch seconds.
    Vault pages are listed from the local mirror (iCloud evicts files)."""
    roots = roots or default_roots()
    home = roots.home
    out = {}

    def add(p, born=None):
        k = page_key(p, roots)
        if k:
            try:
                st = os.stat(p)
                out[k] = born or getattr(st, "st_birthtime", st.st_mtime)
            except OSError:
                pass

    for p in glob.glob(os.path.join(roots.memory, "*.md")):
        add(p)
    for p in glob.glob(os.path.join(home, ".claude/rules/*.md")) + glob.glob(os.path.join(home, ".claude/*.md")):
        add(p)
    for p in glob.glob(os.path.join(home, ".claude/reference/**/*.md"), recursive=True):
        add(p)
    for p in glob.glob(os.path.join(home, ".claude/skills/*/SKILL.md")):
        add(p)
    mirror = os.path.expanduser(mirror)
    added = _mirror_added(mirror)
    for dp, dns, fns in os.walk(mirror):
        dns[:] = [d for d in dns if d not in _SKIP_DIRS and not d.startswith(".")]
        for fn in fns:
            if fn.endswith(".md"):
                rel = os.path.relpath(os.path.join(dp, fn), mirror)
                p = os.path.join(dp, fn)
                k = "vault/" + rel
                try:
                    out[k] = added.get(rel) or os.stat(p).st_mtime
                except OSError:
                    pass
    return out


def _mirror_added(mirror) -> dict:
    """rel path -> epoch the mirror's git first saw it (a stable birth date)."""
    repo = os.path.dirname(mirror)
    try:
        r = subprocess.run(["git", "-C", repo, "log", "--diff-filter=A", "--format=@%at",
                            "--name-only", "--no-renames", "--", os.path.basename(mirror)],
                           capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    out, cur = {}, None
    prefix = os.path.basename(mirror) + "/"
    for ln in r.stdout.splitlines():
        if ln.startswith("@"):
            cur = int(ln[1:])
        elif ln.strip() and cur:
            rel = ln[len(prefix):] if ln.startswith(prefix) else ln
            out[rel] = cur  # log is newest first; keep overwriting to the oldest
    return out


# ---------------------------------------------------------------- store

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime REAL, size INTEGER, scanned_at TEXT);
CREATE TABLE IF NOT EXISTS sessions (id TEXT, file TEXT PRIMARY KEY, source TEXT, start TEXT, end TEXT,
    nonpage_handed INTEGER);
CREATE TABLE IF NOT EXISTS loaded (file TEXT, page TEXT);
CREATE TABLE IF NOT EXISTS opened (file TEXT, page TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS handed (file TEXT, page TEXT, origin TEXT, ts TEXT, used INTEGER);
CREATE INDEX IF NOT EXISTS i_l ON loaded(file); CREATE INDEX IF NOT EXISTS i_o ON opened(file);
CREATE INDEX IF NOT EXISTS i_h ON handed(file);
"""


def open_store(path="~/.helicon/readtrail.db"):
    conn = sqlite3.connect(os.path.expanduser(path))
    conn.executescript(SCHEMA)
    return conn


def transcript_files(days=30):
    cutoff = time.time() - days * 86400
    for source, pat in (("claude", "~/.claude/projects/**/*.jsonl"), ("codex", "~/.codex/sessions/**/*.jsonl")):
        for p in glob.glob(os.path.expanduser(pat), recursive=True):
            if source == "claude" and "/tool-results/" in p:
                continue
            try:
                st = os.stat(p)
            except OSError:
                continue
            if st.st_mtime >= cutoff:
                yield source, p, st


def scan(days=30, store="~/.helicon/readtrail.db", roots=None, cube_path=None, log=None) -> dict:
    """Parse new or changed transcripts into the store. Incremental."""
    roots = roots or default_roots()
    cube_path = cube_path or cube_resolver(roots=roots)
    conn = open_store(store)
    known = {r[0]: (r[1], r[2]) for r in conn.execute("SELECT path, mtime, size FROM files")}
    done = skipped = failed = 0
    for source, p, st in transcript_files(days):
        if known.get(p) == (st.st_mtime, st.st_size):
            skipped += 1
            continue
        try:
            s = (parse_claude if source == "claude" else parse_codex)(p, roots, cube_path)
        except Exception as e:  # one bad file must not stop the scan
            failed += 1
            if log:
                log(f"failed {p}: {type(e).__name__}")
            continue
        for t in ("sessions", "loaded", "opened", "handed"):
            conn.execute(f"DELETE FROM {t} WHERE file=?", (p,))
        conn.execute("INSERT INTO sessions VALUES (?,?,?,?,?,?)",
                     (s["id"], p, source, s["start"], s["end"], s["nonpage_handed"]))
        conn.executemany("INSERT INTO loaded VALUES (?,?)", [(p, k) for k in s["loaded"]])
        conn.executemany("INSERT INTO opened VALUES (?,?,?)", [(p, k, t) for k, t in s["opened"].items()])
        conn.executemany("INSERT INTO handed VALUES (?,?,?,?,?)",
                         [(p, h["page"], h["origin"], h["ts"], int(h["used"])) for h in s["handed"]])
        conn.execute("INSERT OR REPLACE INTO files VALUES (?,?,?,?)",
                     (p, st.st_mtime, st.st_size, time.strftime("%Y-%m-%dT%H:%M:%S")))
        done += 1
        if done % 200 == 0:
            conn.commit()
            if log:
                log(f"parsed {done}")
    conn.commit()
    return {"parsed": done, "unchanged": skipped, "failed": failed}


def _iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(epoch))


def week_report(store="~/.helicon/readtrail.db", now=None, roots=None, pop=None) -> dict:
    """The weekly card numbers. Top pages: last 7 days, ranked by distinct
    sessions that opened them. Unread: population pages older than 30 days
    that no session loaded or opened in 30 days. M2: Helicon-handed pages
    used, 30 days and 7 days. Private and career pages are counted, never named."""
    now = now or time.time()
    conn = open_store(store)
    d7, d30 = _iso(now - 7 * 86400), _iso(now - 30 * 86400)

    def q(sql, *a):
        return conn.execute(sql, a).fetchall()

    sess7 = q("SELECT count(*), sum(source='claude'), sum(source='codex') FROM sessions WHERE start>=?", d7)[0]
    sess30 = q("SELECT count(*), min(start), sum(source='claude'), sum(source='codex') FROM sessions WHERE start>=?", d30)[0]
    rows = q("SELECT o.page, count(DISTINCT o.file) n FROM opened o JOIN sessions s ON s.file=o.file "
             "WHERE s.start>=? GROUP BY o.page ORDER BY n DESC", d7)
    top, hid = [], {"private": 0, "career": 0}
    for page, n in rows:
        h = hidden(page)
        if h:
            hid[h] += 1
            continue
        if len(top) < 10:
            top.append({"page": page, "sessions": n})
    seen = {r[0] for r in q("SELECT o.page FROM opened o JOIN sessions s ON s.file=o.file WHERE s.start>=? "
                            "UNION SELECT l.page FROM loaded l JOIN sessions s ON s.file=l.file WHERE s.start>=?",
                            d30, d30)}
    pop = pop if pop is not None else population(roots)
    eligible = {k for k, born in pop.items() if born <= now - 30 * 86400}
    un = sorted(eligible - seen)
    un_shown = [p for p in un if not hidden(p)]
    by_home = {}
    for p in un_shown:
        home = "/".join(p.split("/")[:2]) if p.startswith("vault/") else p.split("/")[0] if not p.startswith("~/") else "/".join(p.split("/")[:2])
        by_home[home] = by_home.get(home, 0) + 1

    def m2(since, origin="helicon"):
        r = q("SELECT count(*), coalesce(sum(h.used),0), count(DISTINCT h.file) FROM handed h "
              "JOIN sessions s ON s.file=h.file WHERE s.start>=? AND h.origin=?", since, origin)[0]
        return {"handed": r[0], "used": r[1], "sessions": r[2],
                "share": round(r[1] / r[0], 3) if r[0] else None}
    nonpage = q("SELECT coalesce(sum(nonpage_handed),0) FROM sessions WHERE start>=?", d30)[0][0]
    return {
        "generated": _iso(now), "window7_from": d7, "window30_from": d30,
        "sessions_7d": {"all": sess7[0], "claude": sess7[1], "codex": sess7[2]},
        "sessions_30d": {"all": sess30[0], "earliest": sess30[1], "claude": sess30[2], "codex": sess30[3]},
        "top_read_7d": top, "top_hidden": hid,
        "population": len(pop), "population_older_than_30d": len(eligible),
        "unread_30d": len(un), "unread_30d_hidden": len(un) - len(un_shown),
        "unread_30d_by_home": dict(sorted(by_home.items(), key=lambda x: -x[1])),
        "unread_sample": un_shown[:15],
        "m2_helicon_30d": m2(d30), "m2_helicon_7d": m2(d7),
        "m2_router_30d": m2(d30, "router"),
        "m2_ruling_30d": m2(d30, "ruling"), "m2_ruling_7d": m2(d7, "ruling"),
        "helicon_nonpage_handed_30d": nonpage,
    }
