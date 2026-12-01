"""Homes: where each rule, memory and page lives, and what is in the wrong one.

A home is a named place for one kind of item: the rule files, the memory
folder, a playbook folder, a repo's AGENTS.md. Two things go wrong, and both
are silent:

  - The same rule is saved in two homes. One copy gets edited and the other
    does not, and then an agent reads the old one.
  - An item sits in a home without the label that home needs, so no index
    can file it. A memory file with no `type` is the common case.

This module lists both, with paths. It reads files and compares lines. No
model. Private paths are counted, never named.

Homes come from the config:

    "homes": [{"name": "rules", "kind": "rule", "paths": ["~/.claude/rules/*.md"]},
              {"name": "memory", "kind": "memory", "paths": ["~/x/memory/*.md"],
               "needs": ["type"], "allowed": {"type": ["user", "feedback"]}}]

With no config, the Claude Code homes on this machine are used.
"""

import glob
import os
import re

MIN_WORDS = 8
# A file that starts with this marker is a pointer to the item's one home (the
# same marker `helicon map` uses). It is counted, and it is not an item.
STUB_MARKER = "HELICON-STUB:"
_FRONT = re.compile(r"\A---\n(.*?)\n---\n", re.S)
_FIELD = re.compile(r"^[ \t]*([A-Za-z_][\w-]*):[ \t]*(.*)$", re.M)
_WORD = re.compile(r"[a-z0-9']+")

DEFAULT_HOMES = [
    {"name": "global rules", "kind": "rule",
     "paths": ["~/.claude/CLAUDE.md", "~/.claude/rules/*.md"]},
    {"name": "memory", "kind": "memory",
     "paths": ["~/.claude/projects/*/memory/*.md"],
     "skip": ["MEMORY.md"], "needs": ["type"],
     "allowed": {"type": ["user", "feedback", "project", "reference"]}},
]


def settings(config):
    homes = (config or {}).get("homes") or DEFAULT_HOMES
    look = (config or {}).get("lookup") or {}
    return {"homes": homes, "exclude_text": str(look.get("exclude_text") or "")}


def _private(path):
    from helicon.cockpit import PRIVATE_RX
    return bool(PRIVATE_RX.search(path or ""))


def _files(home):
    skip = set(home.get("skip") or [])
    out = []
    for pattern in home.get("paths") or []:
        for path in sorted(glob.glob(os.path.expanduser(pattern), recursive=True)):
            if os.path.isfile(path) and os.path.basename(path) not in skip:
                out.append(path)
    return list(dict.fromkeys(out))


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError:
        return ""


def front_matter(text):
    """Every `key: value` in the front matter, nested keys included."""
    match = _FRONT.match(text)
    if not match:
        return {}
    return {k: v.strip() for k, v in _FIELD.findall(match.group(1))}


def rule_lines(text):
    """(line number, normalised words) for each line long enough to be a rule.
    Front matter, code fences, headings and table rows are left out."""
    out, fenced = [], False
    offset = 0
    match = _FRONT.match(text)
    if match:
        offset = match.group(0).count("\n")
        text = text[match.end():]
    for number, line in enumerate(text.splitlines(), offset + 1):
        raw = line.strip()
        if raw.startswith("```"):
            fenced = not fenced
            continue
        if fenced or not raw or raw.startswith(("#", "|", ">")):
            continue
        words = _WORD.findall(raw.lower())
        if len(words) >= MIN_WORDS:
            out.append((number, " ".join(words)))
    return out


def scan(config):
    from helicon.lookup import _secret
    cfg = settings(config)
    seen = {}       # normalised line -> [(home, path, line number)]
    unlabelled = []
    homes, hidden, pointers = [], 0, 0
    for home in cfg["homes"]:
        files = _files(home)
        homes.append({"name": home.get("name", ""), "kind": home.get("kind", ""),
                      "files": len(files)})
        for path in files:
            if _private(path):
                hidden += 1
                continue
            text = _read(path)
            if text.lstrip().startswith(STUB_MARKER):
                pointers += 1
                continue
            fields = front_matter(text)
            for need in home.get("needs") or []:
                value = fields.get(need, "")
                allowed = (home.get("allowed") or {}).get(need)
                if not value:
                    unlabelled.append({"home": home.get("name", ""), "path": path,
                                       "why": f"no `{need}` in the front matter"})
                elif allowed and value not in allowed:
                    unlabelled.append({"home": home.get("name", ""), "path": path,
                                       "why": f"`{need}: {value}` is not one of {', '.join(allowed)}"})
            for number, norm in rule_lines(text):
                if _secret(norm, cfg["exclude_text"]):
                    continue
                seen.setdefault(norm, []).append((home.get("name", ""), path, number))
    duplicates = []
    for norm, places in seen.items():
        paths = {p for _h, p, _n in places}
        if len(paths) < 2:
            continue
        duplicates.append({
            "text": norm,
            "homes": sorted({h for h, _p, _n in places}),
            "places": [{"home": h, "path": p, "line": n} for h, p, n in places],
        })
    # A rule that crosses two homes is the worse case, so it sorts first.
    duplicates.sort(key=lambda d: (-len(d["homes"]), -len(d["places"]), d["text"]))
    return {
        "homes": homes,
        "hidden_private_files": hidden,
        "pointers": pointers,
        "duplicates": duplicates,
        "duplicates_across_homes": sum(1 for d in duplicates if len(d["homes"]) > 1),
        "unlabelled": unlabelled,
    }


def render(rep, limit=10):
    home = os.path.expanduser("~")

    def short(path):
        return "~" + path[len(home):] if path.startswith(home) else path

    lines = ["Helicon homes: " + ", ".join(
        f"{h['name']} ({h['files']} files)" for h in rep["homes"]) + "."]
    lines.append(
        f"{len(rep['duplicates'])} lines are saved in two or more files "
        f"({rep['duplicates_across_homes']} cross two homes). "
        f"{len(rep['unlabelled'])} files lack the label their home needs. "
        f"{rep['hidden_private_files']} private files were counted, not read. "
        f"{rep.get('pointers', 0)} files are pointers to their home.")
    for dup in rep["duplicates"][:limit]:
        lines.append(f"- SAME LINE in {len(dup['places'])} places: \"{dup['text'][:110]}\"")
        for place in dup["places"][:4]:
            lines.append(f"    {short(place['path'])}:{place['line']}")
    for item in rep["unlabelled"][:limit]:
        lines.append(f"- NO LABEL: {short(item['path'])} ({item['why']})")
    return "\n".join(lines)
