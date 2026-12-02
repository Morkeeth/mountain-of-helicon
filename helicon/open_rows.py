"""Open task rows, each beside the latest ruling that names it.

A task list and a ruling log drift apart. The row keeps the words it was
written with, and a later ruling changes the date, the owner or the next step.
A session that reads the row alone then repeats the old fact with confidence.

This module joins the two by id. For each open row it finds the newest ruling
that names the row's id, in the ruling's `tasks` field or in its text, and
shows both. It does not judge whether they disagree. It puts the newer line
beside the older one, so the reader cannot take the row alone as current.

Read only. No model. Private rulings and excluded text are counted, not shown.
"""

import json
import os
import re

ID = re.compile(r"\b[A-Z][A-Z0-9]+(?:-[A-Z0-9]+)+\b")
_OPEN_HEAD = re.compile(r"^#{1,6}\s+OPEN\b", re.I)
_HEAD = re.compile(r"^#{1,6}\s")
_BOX = re.compile(r"^\s*[-*]\s+\[ \]\s")
_ITEM = re.compile(r"^\s*[-*]\s")


def settings(config):
    raw = dict((config or {}).get("rows") or {})
    look = (config or {}).get("lookup") or {}
    rulings = [os.path.expanduser(p) for p in look.get("rulings") or []]
    return {
        "files": [os.path.expanduser(p) for p in raw.get("files") or []],
        "rulings": rulings[0] if rulings else "",
        "exclude_text": str(look.get("exclude_text") or ""),
    }


def read_rows(path):
    """Open rows of one task file. A file with an OPEN heading gives the list
    items under it. Any other file gives its unticked checkbox lines. A row
    needs an id; a line without one cannot be joined and is left out."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return []
    sectioned = any(_OPEN_HEAD.match(line) for line in lines)
    rows, inside = [], False
    for number, line in enumerate(lines, 1):
        if _HEAD.match(line):
            inside = bool(_OPEN_HEAD.match(line))
            continue
        # Under an OPEN heading only a top-level item is a row. An indented
        # line is a note on the row above it.
        wanted = ((inside and _ITEM.match(line) and not line[:1].isspace())
                  if sectioned else _BOX.match(line))
        if not wanted:
            continue
        found = ID.findall(line)
        if not found:
            continue
        # The id a row declares is the last one after "id", else the first.
        marked = re.search(r"\bid\s*`?(" + ID.pattern + ")", line)
        row_id = marked.group(1) if marked else found[0]
        text = re.sub(r"[*`]", "", _ITEM.sub("", line, count=1)).strip()
        text = re.sub(r"^\[ \]\s*", "", text)
        rows.append({"id": row_id, "text": text, "path": path, "line": number})
    return rows


def read_rulings(path):
    out = []
    if not path or not os.path.isfile(path):
        return out
    with open(path, encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, 1):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("text"):
                row["_line"] = number
                out.append(row)
    return out


def join(rows, rulings, exclude=""):
    """Each row with the newest ruling that names its id."""
    from helicon.lookup import _secret
    by_id = {}
    for ruling in rulings:
        ids = set(ID.findall(str(ruling.get("text") or "")))
        ids.update(str(t) for t in ruling.get("tasks") or [])
        for row_id in ids:
            by_id.setdefault(row_id, []).append(ruling)
    out, seen = [], set()
    for row in rows:
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        named = sorted(by_id.get(row["id"], []),
                       key=lambda r: str(r.get("ts") or ""), reverse=True)
        item = {**row, "rulings": len(named), "ruling": None, "hidden": False}
        if _secret(row["text"], exclude):
            item["hidden"] = True
            item["text"] = ""
        elif named:
            newest = named[0]
            text = str(newest.get("text") or "")
            # Unknown is not public: only a row that says private: false is shown.
            if newest.get("private") is not False or _secret(text, exclude):
                item["hidden"] = True
            else:
                item["ruling"] = {"date": str(newest.get("ts") or "")[:10],
                                  "text": text,
                                  "source": str(newest.get("source") or ""),
                                  "line": newest["_line"]}
        out.append(item)
    return out


def report(config):
    cfg = settings(config)
    rows = []
    for path in cfg["files"]:
        rows.extend(read_rows(path))
    joined = join(rows, read_rulings(cfg["rulings"]), cfg["exclude_text"])
    return {
        "files": cfg["files"],
        "rulings": cfg["rulings"],
        "open": len(joined),
        "with_ruling": sum(1 for r in joined if r["ruling"]),
        "hidden": sum(1 for r in joined if r["hidden"]),
        "no_ruling": sum(1 for r in joined if not r["ruling"] and not r["hidden"]),
        "rows": joined,
    }


def render(rep, limit=0, width=220):
    """Plain text: newest ruling first, one row and one ruling per item."""
    if not rep["files"]:
        return ("Helicon rows: no task file is configured. "
                'Add "rows": {"files": ["<path>"]} to the config.')
    shown = sorted((r for r in rep["rows"] if r["ruling"]),
                   key=lambda r: r["ruling"]["date"], reverse=True)
    if limit:
        shown = shown[:limit]
    lines = [f"Helicon rows: {rep['open']} open, {rep['with_ruling']} have a ruling "
             f"on record that names them, {rep['no_ruling']} have none, {rep['hidden']} hidden "
             "(private). A ruling can be the one that made the row, or a later change: "
             "read its date. Check the object before you act."]
    for row in shown:
        lines.append(f"- {row['id']}")
        lines.append(f"    row:    {row['text'][:width]}")
        lines.append(f"    ruling: {row['ruling']['date']}  {row['ruling']['text'][:width]}")
    return "\n".join(lines)
