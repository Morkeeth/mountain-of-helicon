"""The current ruling for one prompt, or nothing.

`helicon ask` finds the operator's newest decision on a subject. The prompt hook
did not use that search: it used the word match in `lookup.py`, which hands a
ruling that shares words with the prompt whatever its date. This module puts the
`ask` search behind the hook, with three extra gates so that it stays silent on
a prompt that names no subject.

One ruling at most. Read only. No model.

Gates, in order:
  1. The prompt is short enough to be a typed ask, and names two or more
     content words.
  2. Privacy: the prompt and the ruling pass the same exclusion as the lookup.
  3. Anchor: one matched word is a name in the log (a word the rulings write
     with a capital: a product, a tool, a place) or a word used in three rulings
     or fewer (an id, a handle, a PR number). A prompt
     made of common words ("looks good, ship it") names no subject, so there
     is no ruling for it.
  4. Key word: the ruling holds one of the two rarest words of the prompt. A
     ruling that shares only the common half of the prompt is another subject.
  5. Cover: the ruling carries most of the prompt's weighted words.
  6. Current: of the rulings that pass, the newest wins. An older ruling on
     the same subject is never handed over.
"""

import json
import math
import os
import re

from helicon.dated_rulings import _words, rulings_path

DEFAULTS = {
    "enabled": False,       # off until the operator says yes
    "max_prompt_words": 40,
    "min_terms": 2,
    "min_cover": 0.6,
    "rare_count": 3,
    "name_share": 0.7,      # share of a word's uses that carry a capital
}
_DEAD = ("superseded", "retired", "void")


def settings(config):
    raw = dict(((config or {}).get("lookup") or {}).get("current_ruling") or {})
    out = dict(DEFAULTS)
    for key, default in DEFAULTS.items():
        if key in raw:
            out[key] = type(default)(raw[key])
    look = (config or {}).get("lookup") or {}
    out["exclude_text"] = str(look.get("exclude_text") or "")
    paths = [os.path.expanduser(p) for p in look.get("rulings") or []]
    out["path"] = paths[0] if paths else rulings_path()
    return out


def load(path, exclude="", before=""):
    """Rulings that may be handed over. `before` keeps only rows older than an
    ISO time, so a replay cannot answer a prompt with a ruling written from it."""
    from helicon.lookup import _secret
    rows = []
    if not path or not os.path.isfile(path):
        return rows
    with open(path, encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, 1):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            text = str(row.get("text") or "").strip()
            ts = str(row.get("ts") or "")
            # Unknown is not public: a ruling is handed over only when it
            # says private: false outright, the same rule as the page lookup.
            if not text or row.get("private") is not False:
                continue
            if str(row.get("value") or "").lower() in _DEAD:
                continue
            if before and ts >= before:
                continue
            title = str(row.get("title") or "")
            if _secret(text, exclude) or _secret(title, exclude):
                continue
            rows.append({"line": number, "ts": ts, "date": ts[:10], "text": text,
                         "title": title, "source": str(row.get("source") or ""),
                         "path": path})
    return rows


_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9'\-]+")


def names(rows, share=0.7):
    """Words the log writes as names: they carry a capital letter in most of
    their uses (a product, a tool, a place), and are used more than once. A common
    word that opens sentences is also written in lower case elsewhere, so the
    share test drops it. Stemmed like every other word."""
    cap, low = {}, {}
    for row in rows:
        for sentence in re.split(r"[.:;!?]\s+|\n", f"{row['title']}. {row['text']}"):
            for token in _TOKEN.findall(sentence):
                words = _words(token)
                if not words:
                    continue
                side = cap if any(ch.isupper() for ch in token) else low
                side[words[0]] = side.get(words[0], 0) + 1
    return {w for w, n in cap.items()
            if n >= 2 and n / (n + low.get(w, 0)) >= share}


def pick(prompt, rows, cfg=None, name_set=None):
    """The one current ruling this prompt is about, or None."""
    from helicon.lookup import _secret
    cfg = {**DEFAULTS, **(cfg or {})}
    prompt = (prompt or "").strip()
    if not prompt or not rows:
        return None
    if len(prompt.split()) > cfg["max_prompt_words"]:
        return None
    if _secret(prompt, cfg.get("exclude_text", "")):
        return None
    asked = set(_words(prompt))
    if len(asked) < cfg["min_terms"]:
        return None
    bags = [set(_words(f"{r['title']} {r['text']}")) for r in rows]
    total = len(rows)
    seen = {w: sum(1 for bag in bags if w in bag) for w in asked}
    # No extra weight for a capital in the prompt. The anchor gate already
    # asks for a name, and double weight let a name alone carry the cover.
    weight = {w: (math.log((total + 1) / (n + 1)) + 1.0) if n else 0.0
              for w, n in seen.items()}
    full = sum(weight.values())
    if not full:
        return None
    known = sorted((w for w in asked if seen[w]), key=lambda w: seen[w])
    key_words = set(known[:2])
    name_set = names(rows, cfg["name_share"]) if name_set is None else name_set
    # A word used in three rulings or fewer is a subject by itself (an id,
    # a handle, a PR number), whatever its case.
    # In a short log every word is that rare, so the rule needs a long one.
    rare = ({w for w in known if seen[w] <= cfg["rare_count"]}
            if total >= 100 * cfg["rare_count"] else set())
    anchors = (asked & name_set) | rare
    if not anchors:
        return None
    scored = []
    for row, bag in zip(rows, bags):
        hit = sorted(w for w in asked if w in bag)
        if len(hit) < cfg["min_terms"]:
            continue
        if not (anchors & set(hit)) or not (key_words & set(hit)):
            continue
        score = sum(weight[w] for w in hit) / full
        if score >= cfg["min_cover"]:
            scored.append({**row, "score": round(score, 3), "matched": hit})
    if not scored:
        return None
    newest_day = max(r["date"] for r in scored)
    current = [r for r in scored if r["date"] == newest_day]
    current.sort(key=lambda r: (r["score"], r["ts"]), reverse=True)
    same = scored
    hit = current[0]
    hit["key"] = f"ruling:{hit['path']}:{hit['line']}"
    hit["older_on_subject"] = len(same) - len(current)
    return hit


def render(hit):
    """The text injected into the session."""
    older = hit.get("older_on_subject") or 0
    tail = (f" It replaces {older} older ruling(s) on this subject."
            if older else "")
    return ("## Helicon: the current ruling for this prompt\n"
            f"{hit['date'] or 'undated'}: {hit['text']}\n"
            f"source: {hit['source'] or 'not recorded'}\n"
            f"({hit['path']}:{hit['line']}, matched on: {', '.join(hit['matched'])}."
            f"{tail} This is the newest ruling on record, not proof of the "
            "current state. Check the object before you act.)")
