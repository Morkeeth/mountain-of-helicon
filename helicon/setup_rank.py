"""Rank an agent setup and name the first repairs.

The rank is a deterministic rubric over files on disk.  It is not a model
quality score and it does not claim that discovered context reached an agent.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from .context_history import HistoryError, read_source_bytes


SCHEMA = "helicon.setup-rank/1"
_SKIP_DIRS = {".git", "node_modules", "reference", "references", "archive", "archives", "backup", "backups", "cache", "caches"}
_RECEIPT_WORDS = re.compile(r"(?:status|receipt|handover|handoff|report|closeout)", re.I)
_MARKDOWN_LINK = re.compile(r"\[[^\]]+\]\(([^)#]+\.md)(?:#[^)]+)?\)", re.I)
_BARE_LIST_LINK = re.compile(r"^\s*[-*]\s+([\w.-]+\.md)\s*$", re.I | re.M)


def _read_text(path: Path) -> str | None:
    try:
        return read_source_bytes(path).decode("utf-8")
    except (OSError, HistoryError, UnicodeError):
        return None


def _walk_markdown(root: Path):
    for current, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIRS]
        for name in files:
            lowered = name.lower()
            if lowered.endswith(".md") and not lowered.startswith(("archive-", "backup-")):
                yield Path(current) / name


def _memory_files(root: Path) -> tuple[list[Path], list[Path]]:
    indexes, notes, seen = [], [], set()
    memory_dirs = []
    for current, dirs, _ in os.walk(root):
        dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIRS]
        here = Path(current)
        if here.name.lower() in {"memory", "memories"}:
            memory_dirs.append(here)
            dirs[:] = []
    for directory in memory_dirs:
        for path in _walk_markdown(directory):
            resolved = str(path.resolve())
            if resolved in seen:
                continue
            seen.add(resolved)
            # Generated category pages are pointer layers, not memory bodies.
            # Counting them as notes made structured stores look overloaded.
            if path.name.lower() == "memory.md" or path.parent.name.lower() == "index":
                indexes.append(path)
            else:
                notes.append(path)
    return sorted(indexes), sorted(notes)


def _grade(level: int) -> str:
    return "ABCD"[max(0, min(3, level))]


def _memory_dimension(notes: list[Path]) -> dict:
    sizes = []
    unreadable = 0
    receipt_like = 0
    for path in notes:
        try:
            size = path.stat().st_size
        except OSError:
            unreadable += 1
            continue
        sizes.append(size)
        if _RECEIPT_WORDS.search(path.stem):
            receipt_like += 1
    count = len(notes)
    large = sum(size > 15_000 for size in sizes)
    total = sum(sizes)
    if unreadable or count > 500 or large > 20:
        level = 3
    elif count > 250 or large > 5 or receipt_like > 25:
        level = 2
    elif count > 100 or large or receipt_like:
        level = 1
    else:
        level = 0
    return {
        "id": "memory",
        "label": "Memory",
        "grade": _grade(level),
        "level": level,
        "evidence": {
            "notes": count,
            "bytes": total,
            "over_15000_bytes": large,
            "receipt_like_names": receipt_like,
            "unreadable": unreadable,
        },
        "limit": "File counts and names measure load, not memory usefulness or recall.",
    }


def _index_dimension(indexes: list[Path], notes: list[Path]) -> dict:
    lines = 0
    max_lines = 0
    unreadable = 0
    missing_refs = []
    mentioned = set()
    note_names = {p.name.lower() for p in notes}
    for index in indexes:
        body = _read_text(index)
        if body is None:
            unreadable += 1
            continue
        line_count = len(body.splitlines())
        lines += line_count
        max_lines = max(max_lines, line_count)
        for name in _MARKDOWN_LINK.findall(body) + _BARE_LIST_LINK.findall(body):
            key = Path(name).name.lower()
            mentioned.add(key)
            if key == "memory.md":
                continue
            local = index.parent / name
            memory_root = next((parent for parent in (index, *index.parents)
                                if parent.name.lower() in {"memory", "memories"}), index.parent)
            try:
                local.resolve().relative_to(memory_root.resolve())
                is_memory_link = True
            except ValueError:
                is_memory_link = False
            if is_memory_link and not local.exists() and key not in note_names:
                missing_refs.append(f"{index}:{name}")
    coverage = None if not notes else round(len(mentioned & note_names) / len(note_names), 3)
    if not indexes or unreadable:
        level = 3
    elif missing_refs or max_lines > 300 or (coverage is not None and coverage < 0.25):
        level = 2
    elif max_lines > 150 or (coverage is not None and coverage < 0.75):
        level = 1
    else:
        level = 0
    return {
        "id": "index",
        "label": "Index",
        "grade": _grade(level),
        "level": level,
        "evidence": {
            "indexes": len(indexes),
            "lines": lines,
            "largest_index_lines": max_lines,
            "note_name_coverage": coverage,
            "missing_references": len(missing_refs),
            "unreadable": unreadable,
        },
        "examples": missing_refs[:3],
        "limit": "Name coverage checks navigation only. It does not prove retrieval or a correct answer.",
    }


_COLLAB_RULES = {
    "owner": (r"\b(?:owner|ownership|assigned|lane)\b", "Name one owner and scope for each agent."),
    "isolation": (r"\b(?:worktree|isolated checkout|write boundary|single writer)\b", "Give each writing agent its own worktree or explicit single-writer boundary."),
    "handoff": (r"\b(?:handoff|handover)\b.*\b(?:evidence|receipt|path|commit|result)\b|\b(?:evidence|receipt)\b.*\b(?:handoff|handover)\b", "Require a handoff with evidence paths and observed state."),
    "conflict": (r"\b(?:conflict|disagree)\w*\b.*\b(?:latest|newest|human|decision)\b|\b(?:latest|newest) decision\b", "Resolve agent conflicts toward the newest human decision."),
    "outward": (r"\b(?:publish|send|submit|deploy|merge)\b.*\b(?:authori[sz]|approval|human|owner|click)\b|\boutward act", "Reserve outward acts for explicit human authority."),
}


def _rules_dimension(root: Path) -> dict:
    candidates = []
    for name in ("CLAUDE.md", "AGENTS.md", "AGENTS.override.md", ".cursorrules"):
        path = root / name
        if path.is_file():
            candidates.append(path)
    # A home setup is split across agent-specific directories. Include the
    # instruction surfaces those agents really read, while keeping fixtures
    # and repository scans bounded to their supplied root.
    if root.name == ".claude":
        home = root.parent
        for path in (home / ".codex/AGENTS.md", home / ".cursor/AGENTS.md", home / ".cursor/rules"):
            if path.is_file():
                candidates.append(path)
            elif path.is_dir():
                candidates.extend(_walk_markdown(path))
    for directory in (root / "rules", root / ".claude/rules", root / ".cursor/rules"):
        if directory.is_dir():
            candidates.extend(_walk_markdown(directory))
    bodies, unreadable = [], 0
    for path in sorted(set(candidates)):
        body = _read_text(path)
        if body is None:
            unreadable += 1
        else:
            bodies.append(body)
    joined = "\n".join(bodies)
    present = {key: bool(re.search(pattern, joined, re.I | re.S)) for key, (pattern, _) in _COLLAB_RULES.items()}
    missing = [key for key, yes in present.items() if not yes]
    if unreadable or len(missing) >= 4:
        level = 3
    elif len(missing) >= 2:
        level = 2
    elif missing:
        level = 1
    else:
        level = 0
    return {
        "id": "agent-to-agent",
        "label": "Agent-to-agent rules",
        "grade": _grade(level),
        "level": level,
        "evidence": {"rule_files": len(bodies), "present": present, "missing": missing, "unreadable": unreadable},
        "missing_rules": [_COLLAB_RULES[key][1] for key in missing],
        "limit": "Rule text on disk does not prove delivery or compliance in a live run.",
    }


def rank_setup(path: str | Path) -> dict:
    root = Path(path).expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"Setup directory does not exist: {root}")
    indexes, notes = _memory_files(root)
    dimensions = [_memory_dimension(notes), _index_dimension(indexes, notes), _rules_dimension(root)]
    worst = max(item["level"] for item in dimensions)
    recommendations = []
    by_id = {item["id"]: item for item in dimensions}
    if by_id["memory"]["level"]:
        e = by_id["memory"]["evidence"]
        recommendations.append({
            "priority": len(recommendations) + 1,
            "action": "Cut memory",
            "why": f"{e['notes']} notes, {e['over_15000_bytes']} over 15 KB, {e['receipt_like_names']} receipt-like names.",
            "next": "Keep current decisions, durable facts, addresses and preferences. Move work receipts and replaced notes to an archive outside active memory.",
        })
    if by_id["index"]["level"]:
        e = by_id["index"]["evidence"]
        broken = bool(e["missing_references"]) or e["note_name_coverage"] is None or e["note_name_coverage"] < 0.75
        recommendations.append({
            "priority": len(recommendations) + 1,
            "action": "Rebuild the index" if broken else "Trim the largest index",
            "why": f"{e['indexes']} index files, {e['lines']} total lines, largest {e['largest_index_lines']} lines, note-name coverage {e['note_name_coverage']}.",
            "next": ("Make one short front-door map. Point each subject to one current page and keep replaced decisions as dated history."
                     if broken else "Keep the working pointer hierarchy. Split only the largest category page so the front door stays short."),
        })
    if by_id["agent-to-agent"]["level"]:
        e = by_id["agent-to-agent"]["evidence"]
        recommendations.append({
            "priority": len(recommendations) + 1,
            "action": "Create agent-to-agent rules",
            "why": "Missing: " + ", ".join(e["missing"]),
            "next": "Define ownership, isolated writes, evidence handoffs, conflict precedence and outward authority in the setup agents actually read.",
        })
    return {
        "schema": SCHEMA,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "path": str(root),
        "rank": {"grade": _grade(worst), "level": worst + 1, "of": 4, "basis": "worst measured dimension"},
        "dimensions": dimensions,
        "recommendations": recommendations,
        "limits": [
            "This ranks setup hygiene against a published rubric, not people or agent quality.",
            "Discovery is not delivery, use or benefit.",
            "No file is changed and no content leaves this machine.",
        ],
    }


def render_rank(report: dict) -> str:
    rank = report["rank"]
    lines = [
        "RANK YOUR SETUP",
        report["path"],
        "",
        f"RANK {rank['grade']}  ({rank['level']} of {rank['of']}, worst measured dimension)",
    ]
    for item in report["dimensions"]:
        evidence = item["evidence"]
        if item["id"] == "memory":
            detail = f"{evidence['notes']} notes · {evidence['over_15000_bytes']} over 15 KB · {evidence['receipt_like_names']} receipt-like names"
        elif item["id"] == "index":
            detail = f"{evidence['indexes']} files · {evidence['lines']} lines · {evidence['note_name_coverage']} name coverage"
        else:
            detail = f"{len(evidence['present']) - len(evidence['missing'])} of {len(evidence['present'])} rules present"
        lines.append(f"  {item['grade']}  {item['label']:<22} {detail}")
    lines.extend(["", "RECOMMENDATIONS"])
    if report["recommendations"]:
        for item in report["recommendations"]:
            lines.extend([f"  {item['priority']}. {item['action']}", f"     {item['why']}", f"     {item['next']}"])
    else:
        lines.append("  No repair triggered by this rubric.")
    lines.extend(["", "LIMITS", "  Setup hygiene only. Discovery does not prove delivery, use or better work.", "  Read-only. Nothing uploaded."])
    return "\n".join(lines)


def main(argv=None):
    import argparse

    parser = argparse.ArgumentParser(prog="helicon rank-setup")
    parser.add_argument("path", nargs="?", default="~/.claude", help="Agent setup directory (default: ~/.claude)")
    parser.add_argument("--json", action="store_true", help="Emit the versioned local report")
    args = parser.parse_args(argv)
    try:
        report = rank_setup(args.path)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2) if args.json else render_rank(report))


if __name__ == "__main__":
    main()
