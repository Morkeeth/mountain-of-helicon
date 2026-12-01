"""helicon map: one generated map of index hubs, and a check that can go red.

The map lists one hub per area (the only current index for that area). The check
fails when a hub is missing or stale, when a copy marked for retirement is not yet
a pointer stub, when a new index-named file appears outside every hub, or when an
agent memory folder other than the main one holds its own notes.

Config is a JSON file (default ~/.helicon/index-hubs.json); nothing personal is
hard-coded here. Read-only except for writing the map itself with --write.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

DEFAULT_CONFIG = Path("~/.helicon/index-hubs.json").expanduser()
INDEX_NAME = re.compile(
    r"(?:"
    r"(index|registry|glance|catalog|(^|[-_ ])map)[^/]*"
    r"|[^/]*(?:handbook|playbook)[^/]*"
    r")\.(md|json|txt|tsv)$",
    re.I,
)
STUB_MARKER = "HELICON-STUB:"
# Folders that hold history, never a current index.
DEFAULT_IGNORE = [
    r"/20\d\d-\d\d-\d\d", r"run-20\d\d", r"/archive/", r"/Archive/", r"/99 Archive/", r"/backups?/",
    r"/\.git/", r"/node_modules/", r"/__pycache__/", r"/\.obsidian/", r"/\.trash/", r"/private/",
    r"\.bak", r"/glance/",
]


def _x(p: str) -> str:
    return os.path.expanduser(p)


def load_config(path: Path) -> dict:
    cfg = json.loads(path.read_text())
    cfg.setdefault("ignore", [])
    cfg.setdefault("history", [])
    cfg.setdefault("retire", [])
    cfg.setdefault("scan_roots", [])
    return cfg


def age_days(p: str, now: float) -> float:
    return (now - os.stat(p).st_mtime) / 86400


def is_stub(p: str) -> bool:
    try:
        with open(p, encoding="utf-8", errors="replace") as fh:
            return STUB_MARKER in fh.read(2000)
    except OSError:
        return False


def _rel_file(root: str, file_path: str) -> str:
    root = _x(root).rstrip("/")
    file_path = os.path.normpath(file_path)
    if not file_path.startswith(root):
        file_path = os.path.normpath(_x(file_path))
    return file_path[len(root):].lstrip("/")


def walk_indexes(root: str, depth: int, ignore: list[re.Pattern]):
    root = _x(root)
    if not os.path.isdir(root):
        return
    base = root.rstrip("/").count("/")
    for dp, dn, fn in os.walk(root):
        d = dp.rstrip("/").count("/") - base
        rel = dp[len(root):] + "/"
        if any(rx.search(rel) for rx in ignore):
            dn[:] = []
            continue
        dn[:] = [x for x in dn if not x.startswith(".")] if d < depth else []
        for f in fn:
            if INDEX_NAME.search(f):
                p = os.path.join(dp, f)
                if not any(rx.search(rel + f) for rx in ignore):
                    yield p


def check(cfg: dict, now: float | None = None) -> dict:
    now = now or time.time()
    ignore = [re.compile(r) for r in DEFAULT_IGNORE + cfg["ignore"]]
    history = [re.compile(r) for r in cfg.get("history", [])]
    red, rows = [], []
    known: set[str] = set()
    if cfg.get("map_out"):
        known.add(os.path.realpath(_x(cfg["map_out"])))  # the map is not a competing index

    for hub in cfg["hubs"]:
        path = _x(hub["hub"])
        known.add(os.path.realpath(path))
        for c in hub.get("children", []):
            known.add(os.path.realpath(_x(c)))
        row = {"area": hub["area"], "hub": hub["hub"], "built_by": hub.get("built_by", "hand"),
               "owner": hub.get("owner", "unassigned"), "private": bool(hub.get("private"))}
        if not os.path.exists(path):
            row["state"] = "MISSING"
            red.append(f"hub missing: {hub['area']}")
        else:
            age = age_days(path, now)
            row["age_days"] = round(age, 1)
            limit = hub.get("max_age_days")
            if limit is not None and age > limit:
                row["state"] = "STALE"
                red.append(f"hub stale: {hub['area']} ({age:.0f} days, limit {limit})")
            else:
                row["state"] = "OK"
        rows.append(row)

    pending = []
    for r in cfg["retire"]:
        path = _x(r["path"])
        known.add(os.path.realpath(path))
        if os.path.exists(path) and not is_stub(path):
            pending.append(r["path"])
    if pending:
        red.append(f"retired copies not yet pointer stubs: {len(pending)}")

    unlisted = []
    history_count = 0
    for root in cfg["scan_roots"]:
        for p in walk_indexes(root["path"], root.get("depth", 3), ignore):
            if os.path.realpath(p) in known or is_stub(p):
                continue
            rel = _rel_file(root["path"], p)
            if any(rx.search(rel) for rx in history):
                history_count += 1
                continue
            unlisted.append(p)
    unlisted = sorted(set(unlisted))
    if unlisted:
        red.append(f"index-named files outside every hub: {len(unlisted)}")

    side = []
    mem_root, main = cfg.get("memory_root"), cfg.get("main_memory")
    if mem_root and main:
        main_real = os.path.realpath(_x(main))
        for d in sorted(Path(_x(mem_root)).glob("*/memory")):
            if os.path.realpath(d) == main_real:
                continue
            notes = [f for f in d.glob("*.md") if f.name != "MEMORY.md"]
            if notes:
                side.append({"folder": str(d), "notes": len(notes)})
        if side:
            red.append(f"side memories not linked to the main memory: {len(side)}")

    projects = project_rows(cfg.get("projects"))
    unmapped = [r["project"] for r in projects if r["state"] == "UNMAPPED"]
    if unmapped:
        red.append(f"projects with no repo, page or link: {len(unmapped)}")

    return {"status": "RED" if red else "GREEN", "red": red, "hubs": rows,
            "pending_stubs": pending, "unlisted": unlisted, "history_count": history_count,
            "side_memories": side, "projects": projects,
            "checked_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now))}


CLOSED = {"CANCELLED", "DEAD", "KILLED", "ARCHIVED", "CLOSED"}


def project_rows(pcfg: dict | None) -> list[dict]:
    """One row per curated project: where its code, page, live link and approved design live."""
    if not pcfg:
        return []
    src = json.loads(Path(_x(pcfg["source"])).read_text())
    code_root, pages = _x(pcfg.get("code_root", "~/CODE")), _x(pcfg.get("pages_root", ""))
    rows = []
    for key, v in sorted(src.items()):
        if key.startswith("_") or not isinstance(v, dict):
            continue
        if str(v.get("status", "")).upper() in CLOSED:
            continue
        name = v.get("product") or key
        repo = os.path.join(code_root, key)
        page = next((os.path.join(pages, n) for n in (name, key) if pages and os.path.isdir(os.path.join(pages, n))), None)
        row = {"project": name, "repo": repo if os.path.isdir(repo) else None, "gh": v.get("gh"),
               "url": v.get("url") or v.get("live"), "page": page,
               "locked": os.path.isfile(os.path.join(repo, "LOCKED.md")),
               "agents": os.path.isfile(os.path.join(repo, "AGENTS.md"))}
        row["state"] = "OK" if (row["repo"] or row["page"] or row["url"] or row["gh"]) else "UNMAPPED"
        rows.append(row)
    return rows


def render_map(result: dict) -> str:
    out = ["# MAP: one hub per area", "",
           f"Generated by `helicon map --write` at {result['checked_at']}. Do not hand edit; edit the hubs list "
           "(~/.helicon/index-hubs.json) and rerun. Each area has exactly one current index, its hub. "
           "Anything else that looks like an index is a child of a hub, a dated snapshot, or a pointer stub.", "",
           f"Check: **{result['status']}**" + ("" if not result["red"] else ": " + "; ".join(result["red"])), "",
           f"Dated snapshots skipped (treated as history): {result.get('history_count', 0)}", "",
           "| Area | Hub | Built by | Owner | Age (days) | State |", "|---|---|---|---|---:|---|"]
    for r in result["hubs"]:
        hub = "private (path kept off this map)" if r["private"] else f"`{r['hub']}`"
        out.append(f"| {r['area']} | {hub} | {r['built_by']} | {r['owner']} | {r.get('age_days', '')} | {r['state']} |")
    if result.get("projects"):
        home = os.path.expanduser("~")
        short = lambda p: p.replace(home, "~") if p else "none"
        out += ["", "## Projects", "", "| Project | Repo | Page | Live | Approved design | Agent notes | State |",
                "|---|---|---|---|---|---|---|"]
        for r in result["projects"]:
            out.append(f"| {r['project']} | {short(r['repo'])} | {short(r['page'])} | {r['url'] or 'none'} | "
                       f"{'LOCKED.md' if r['locked'] else 'none'} | {'AGENTS.md' if r['agents'] else 'none'} | {r['state']} |")
    out += ["", "Full findings: `helicon map --check --json`."]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="helicon map", description=__doc__.splitlines()[0])
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--check", action="store_true", help="exit 1 when RED")
    ap.add_argument("--write", action="store_true", help="write the map file named in the config")
    ap.add_argument("--json", action="store_true", help="print the full result as JSON")
    ap.add_argument("--line", action="store_true",
                     help="one line for hooks: MAP GREEN or MAP RED: … (always exit 0)")
    a = ap.parse_args(argv)
    cfg = load_config(a.config)
    result = check(cfg)
    private = {_x(h["hub"]) for h in cfg["hubs"] if h.get("private")}
    if a.line:
        if result["status"] == "GREEN":
            print("MAP GREEN")
        else:
            print("MAP RED: " + "; ".join(result["red"]))
        return 0
    if a.json:
        safe = dict(result, hubs=[dict(r, hub="private") if r["private"] else r for r in result["hubs"]])
        print(json.dumps(safe, indent=1))
    else:
        print(f"{result['status']}" + ("" if not result["red"] else ": " + "; ".join(result["red"])))
    if a.write and cfg.get("map_out"):
        Path(_x(cfg["map_out"])).write_text(render_map(result))
    assert not any(p in render_map(result) for p in private)
    return 1 if (a.check and result["status"] == "RED") else 0


if __name__ == "__main__":
    sys.exit(main())
