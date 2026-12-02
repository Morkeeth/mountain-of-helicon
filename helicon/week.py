"""The weekly index card: one page, a few checks, at most three decisions.

Helicon has four jobs for one person's agent knowledge: file each thing in the
right home, hand the right page at the right time, show what is read, and keep
the store healthy. Each job has a check that already exists as its own
command. This module runs them together and prints one card.

There is no blended score. Each check is green, red, not measured, or a plain
count, and the card says how many are green. A check that cannot run says so;
it is never counted as green. A count has no pass mark, so it is never green
or red.

Two red rules need history, so the card can keep one line per run in a small
file (`--record`): the unread-page count is red only when it rose two readings
in a row, at least six days apart. Until three readings exist it is not
measured. The handed-pages-used share is judged only while a hand-over (the
page lookup or the ruling hook) is switched on.

At most three decisions are asked of the operator, the reddest first. A
finding a machine can settle is not a decision and is not listed as one.
"""

import os
import time

MAX_DECISIONS = 3


def _try(fn):
    try:
        return fn(), None
    except Exception as error:  # a broken check is "not measured", never green
        return None, f"{type(error).__name__}: {error}"


def _map(hubs_config):
    from pathlib import Path
    from helicon import index_map
    path = Path(os.path.expanduser(hubs_config)) if hubs_config else index_map.DEFAULT_CONFIG
    if not path.is_file():
        raise FileNotFoundError(f"no hub config at {path}")
    return index_map.check(index_map.load_config(path))


def _history(path):
    import json
    out = []
    if not path or not os.path.isfile(os.path.expanduser(path)):
        return out
    with open(os.path.expanduser(path), encoding="utf-8") as handle:
        for line in handle:
            try:
                row = json.loads(line)
                out.append((float(row["at"]), int(row["unread"])))
            except (ValueError, KeyError, TypeError):
                continue
    return sorted(out)


def _record(path, unread, now=None):
    import json
    path = os.path.expanduser(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"at": now or time.time(), "unread": unread}) + "\n")


def _rising(past, unread, now=None, gap_days=6):
    """Red only when the count rose two readings in a row, each at least
    `gap_days` after the one before. Fewer than two such earlier readings
    means the trend is not measured yet."""
    now = now or time.time()
    picked, edge = [], now
    for at, value in reversed(past):
        if edge - at >= gap_days * 86400:
            picked.append(value)
            edge = at
        if len(picked) == 2:
            break
    if len(picked) < 2:
        return "not measured", f"The trend needs three weekly readings; {len(picked) + 1} so far."
    last, before = picked
    if unread > last > before:
        return "red", f"It rose two weeks in a row ({before}, {last}, {unread})."
    return "green", f"It did not rise two weeks in a row ({before}, {last}, {unread})."


def collect(config, trail_store="~/.helicon/readtrail.db", hubs_config="",
            history="~/.helicon/week-history.jsonl", record=False):
    from helicon import homes, open_rows, readtrail
    checks, decisions = [], []

    # Job 1, file it right: the hub map and the homes.
    result, error = _try(lambda: _map(hubs_config))
    if error:
        checks.append({"job": "file it right", "name": "index map", "state": "not measured", "detail": error})
    else:
        red = result.get("red") or []
        red = red if isinstance(red, list) else []
        checks.append({"job": "file it right", "name": "index map",
                       "state": "red" if result["status"] == "RED" else "green",
                       "detail": "; ".join(red[:3]) or "every area has one current hub"})
        stale = [r for r in red if r.startswith("hub stale")]
        if stale:
            decisions.append((3, f"{len(stale)} index hubs are stale ({stale[0].replace('hub stale: ', '')}). "
                                 "Refresh them, or raise their age limit."))

    result, error = _try(lambda: homes.scan(config))
    if error:
        checks.append({"job": "file it right", "name": "homes", "state": "not measured", "detail": error})
    else:
        dups, lost = len(result["duplicates"]), len(result["unlabelled"])
        copied = set()
        for dup in result["duplicates"]:
            names = {os.path.basename(p["path"]) for p in dup["places"]}
            if len(names) == 1 and len({p["path"] for p in dup["places"]}) > 1:
                copied |= names
        checks.append({"job": "file it right", "name": "homes",
                       "state": "red" if (dups or lost) else "green",
                       "detail": f"{dups} lines saved in two or more files, {len(copied)} whole files copied "
                                 f"into a second folder, {lost} files without their label"})
        if copied:
            decisions.append((2, f"{len(copied)} memory files exist in two folders under the same name. "
                                 "Keep one folder as the home and turn the other copies into pointers."))
        if lost:
            decisions.append((1, f"{lost} memory files have no type, so no index can file them. Sort or delete them."))

    # Job 2, the right page at the right time: open rows against rulings.
    result, error = _try(lambda: open_rows.report(config))
    if error or not (result or {}).get("files"):
        checks.append({"job": "right page, right time", "name": "open rows",
                       "state": "not measured", "detail": error or "no task file is configured"})
    else:
        # A count, not a pass mark: a ruling that names a row may be the one
        # that made it. The pairs still need a reader, so it stays a decision.
        checks.append({"job": "right page, right time", "name": "open rows", "state": "count",
                       "detail": f"{result['open']} open, {result['with_ruling']} have a ruling on record "
                                 f"that names them, {result['no_ruling']} have none"})
        if result["with_ruling"]:
            decisions.append((4, f"{result['with_ruling']} of {result['open']} open task rows have a ruling that "
                                 "names them. Show the row and the ruling together at session start, yes or no."))

    # Job 3, show what is read: the read trail.
    look = (config or {}).get("lookup") or {}
    handing = bool(look.get("enabled")) and bool(look.get("pages") or look.get("rulings"))
    handing = handing or bool((look.get("current_ruling") or {}).get("enabled"))
    store = os.path.expanduser(trail_store)
    if not os.path.isfile(store):
        checks.append({"job": "show what is read", "name": "read trail",
                       "state": "not measured", "detail": "no read-trail store; run: helicon trail scan"})
    else:
        result, error = _try(lambda: readtrail.week_report(store=trail_store))
        if error:
            checks.append({"job": "show what is read", "name": "read trail", "state": "not measured", "detail": error})
        else:
            age_h = (time.time() - os.path.getmtime(store)) / 3600
            checks.append({"job": "show what is read", "name": "read trail",
                           "state": "red" if age_h > 48 else "green",
                           "detail": f"scanned {age_h:.0f} h ago, {result['sessions_7d']['all']} sessions in 7 days"})
            m2 = result["m2_helicon_30d"]
            ruling = result.get("m2_ruling_30d") or {"handed": 0, "used": 0, "share": None}
            numbers = (f"pages listed by Helicon then opened or cited: {m2['used']} of {m2['handed']}; "
                       f"handed rulings said back: {ruling['used']} of {ruling['handed']}")
            if not handing:
                state, numbers = "not measured", "the hand-over is switched off. " + numbers
            else:
                shares = [x["share"] for x in (m2, ruling) if x.get("share") is not None]
                state = "not measured" if not shares else ("red" if min(shares) < 0.5 else "green")
            checks.append({"job": "show what is read", "name": "handed pages used (M2)",
                           "state": state, "detail": numbers})
            unread, older = result["unread_30d"], result["population_older_than_30d"]
            past = _history(history)
            state, note = _rising(past, unread)
            checks.append({"job": "keep it healthy", "name": "unread pages (M3)", "state": state,
                           "detail": f"{unread} of {older} pages older than 30 days were not opened in 30 days. {note}"})
            if record and history:
                _record(history, unread)

    decisions.sort(key=lambda d: -d[0])
    return {
        "generated": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "checks": checks,
        "green": sum(1 for c in checks if c["state"] == "green"),
        "red": sum(1 for c in checks if c["state"] == "red"),
        "not_measured": sum(1 for c in checks if c["state"] == "not measured"),
        "counts": sum(1 for c in checks if c["state"] == "count"),
        "decisions": [text for _rank, text in decisions[:MAX_DECISIONS]],
        "decisions_held_back": max(0, len(decisions) - MAX_DECISIONS),
    }


def render(card):
    mark = {"green": "GREEN", "red": "RED  ", "not measured": "  ?  ", "count": "COUNT"}
    lines = [f"Helicon week, {card['generated'][:10]}: {card['green']} green, {card['red']} red, "
             f"{card['not_measured']} not measured, {card['counts']} plain counts, "
             f"of {len(card['checks'])} lines."]
    for check in card["checks"]:
        lines.append(f"  {mark[check['state']]}  {check['name']} ({check['job']}): {check['detail']}")
    if card["decisions"]:
        lines.append("Decisions for you, most important first:")
        for number, text in enumerate(card["decisions"], 1):
            lines.append(f"  {number}. {text}")
        if card["decisions_held_back"]:
            lines.append(f"  ({card['decisions_held_back']} more held back. The card asks three at most.)")
    else:
        lines.append("No decision is needed this week.")
    return "\n".join(lines)
