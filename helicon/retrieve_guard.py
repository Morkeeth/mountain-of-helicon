"""Guarded retrieve — the read side of the ruling engine (Continuity + Truth).

The guard (`helicon.guard.guard_output`) stops a WRITE that re-asserts a fact a human
ruled wrong. Guarded retrieve does the mirror on READ: before an agent believes the
context it just retrieved, that context is filtered through the same human rulings.

Two things come back:
  1. the *trusted answer* — for any topic the question is about, the value the human
     ruled current (and the values ruled wrong);
  2. the retrieved memory split into `safe_context` (nothing contradicts a ruling)
     and `flagged_context` (still carries a ruled-wrong value), so a stale fact never
     silently rides into the agent's belief.

Same rulings, other direction: the guard stops bad writes; this stops bad beliefs.
It is read-only — it retrieves and screens, it never mutates a memory or a ruling.
"""

import re

from helicon.dated_rulings import hidden_notice, match_rulings
from helicon.guard import _load_factual_resolutions, guard_output


def _topics_in_task(resolutions: list[dict], task: str) -> list[dict]:
    """Rulings whose topic noun appears in the question — the ones it's asking about."""
    low = (task or "").lower()
    return [r for r in resolutions if r["topic"] and r["topic"].lower() in low]


def _renames_in_task(conn, task: str) -> list[dict]:
    """Read exact old names from the recorded rename table.

    The latest declaration for an old name wins. Follow subsequent declarations
    to the final name; a cycle supplies no trusted answer.
    """
    from helicon.aliases import _word, list_aliases

    latest = {a['old_name'].casefold(): a for a in list_aliases(conn)}
    answers = []
    for alias in latest.values():
        if not _word(alias['old_name']).search(task or ''):
            continue
        chain, seen = [], set()
        step = alias
        while step and step['old_name'].casefold() not in seen:
            seen.add(step['old_name'].casefold())
            chain.append(step)
            step = latest.get(step['new_name'].casefold())
        if step:  # a cycle is not evidence of a current name
            continue
        answers.append({
            'kind': 'rename', 'topic': f"{alias['old_name']} name",
            'answer': chain[-1]['new_name'],
            'ruled_wrong': [a['old_name'] for a in chain],
            'ruling_id': chain[-1]['id'],
            'resolved_at': chain[-1]['renamed_at'],
            'provenance': [dict(a) for a in chain],
        })
    return answers


def _standing(conn, memory: dict, today=None) -> dict:
    """Label one retrieved memory current or history, by the signals of `helicon truth`.

    The retriever returns a note that says RETIRED on its first line, or that holds a
    deadline long past, the same way it returns a live one. This reads the stored
    note and says which it is, so an old claim is not handed over as today's."""
    import json

    from helicon.truth import history_reason

    try:
        row = conn.execute("SELECT content, metadata FROM helicon_cubes WHERE id = ?", (memory["id"],)).fetchone()
    except Exception:
        row = None
    text = (row["content"] if row else "") or f"{memory.get('title', '')}\n{memory.get('content_preview', '')}"
    status = ""
    try:
        meta = json.loads(row["metadata"]) if row and row["metadata"] else {}
        front = meta.get("frontmatter") if isinstance(meta.get("frontmatter"), dict) else {}
        status = str(meta.get("status") or front.get("status") or "")
    except (ValueError, TypeError, AttributeError):
        pass
    reason = history_reason(text, status=status, today=today)
    return {**memory, "standing": "history" if reason else "current", "history_reason": reason}


def guarded_context(conn, task: str, limit: int = 10, max_tokens: int = 4000,
                    include_private: bool = False, today=None) -> dict:
    """Retrieve context for `task`, then screen every retrieved memory through the
    compiled rulings. `conn` must have `row_factory = sqlite3.Row` (as the API and CLI
    connect it) — the ruling loader reads rows by column name.

    `include_private` lets the operator's own terminal read rulings marked private.
    The MCP server never passes it, so an agent cannot reach those rows."""
    from helicon.mcp_server import _proactive_context

    base = _proactive_context(conn, task, limit=limit, max_tokens=max_tokens)
    resolutions = _load_factual_resolutions(conn)

    trusted = [
        {
            "topic": r["topic"],
            "answer": r["true_value"],
            "ruled_wrong": r["wrong_values"],
            "ruling_id": r["audit_id"],
            "resolved_at": r["resolved_at"],
        }
        for r in _topics_in_task(resolutions, task)
    ]
    renames = _renames_in_task(conn, task)
    trusted.extend(renames)

    safe, flagged = [], []
    for m in base.get("relevant_memories", []):
        text = f"{m.get('title', '')} {m.get('content_preview', '')}"
        g = guard_output(conn, text)
        critical = [v for v in g.get("violations", []) if v.get("severity") == "critical"]
        if critical:
            v = critical[0]
            flagged.append(
                {
                    **m,
                    "ruling_conflict": {
                        "message": v.get("message"),
                        "provenance": v.get("provenance"),
                    },
                }
            )
        else:
            safe.append(_standing(conn, m, today=today))
    # Current notes first. A note that is history stays readable, labelled as history.
    safe.sort(key=lambda m: m["standing"] == "history")

    dated = match_rulings(task, include_private=include_private)
    naming = r'\b(?:name|names|renamed|rename|called)\b'
    # Only a name question changes the interpretation of dated context. A
    # shipping/date question that happens to use an old name keeps its context.
    short_definition = any(
        re.fullmatch(r'\s*what\s+is\s+(?:the\s+)?' + re.escape(a['ruled_wrong'][0]) + r'[?.!\s]*',
                     task or '', re.I)
        for a in renames
    )
    if renames and (re.search(naming, task or '', re.I) or short_definition):
        # Lexical matches such as "relayed" do not decide a project's name.
        # Keep those records readable without calling them the current answer.
        entity_names = {name for a in renames for name in a['ruled_wrong'] + [a['answer']]}
        from helicon.aliases import _word
        dated = [
            r if any(_word(name).search(r['text']) for name in entity_names)
            and (re.search(naming, r['text'], re.I)
                 or sum(bool(_word(name).search(r['text'])) for name in entity_names) >= 2)
            else {**r, 'standing': 'related', 'newest': False}
            for r in dated
        ]
    return {
        "task": task,
        "trusted_answer": trusted,          # what the rulings say is true, for topics asked about
        "dated_rulings": dated,             # the operator's quoted decisions that cover the question
        "rulings_notice": hidden_notice(dated),  # set when a newer ruling exists that this caller cannot read
        "safe_context": safe,               # retrieved memory no ruling contradicts
        "flagged_context": flagged,         # retrieved memory that still asserts a ruled-wrong value
        "suppressed_count": len(flagged),
        "history_count": sum(1 for m in safe if m["standing"] == "history"),
        "memory_health": base.get("memory_health"),
        "open_contradictions": base.get("open_contradictions", []),
    }


def format_guarded_context(res: dict) -> str:
    """Human-readable rendering for the CLI."""
    lines = [f'\n  Guarded retrieve for: "{res["task"]}"']

    if res["trusted_answer"]:
        lines.append("\n  Trusted answer (per your rulings):")
        for t in res["trusted_answer"]:
            wrong = ", ".join(t["ruled_wrong"]) if t["ruled_wrong"] else "—"
            kind = 'alias' if t.get('kind') == 'rename' else 'ruling'
            lines.append(
                f"    • {t['topic']} = {t['answer']}   "
                f"(ruled wrong: {wrong} · {kind} #{t['ruling_id']})"
            )
    elif not res.get("dated_rulings"):
        lines.append("\n  Trusted answer: no ruling covers this topic — treat retrieved context as unverified.")

    if res.get("dated_rulings"):
        lines.append("\n  Rulings on record (the newest decision on a subject wins):")
        if res.get("rulings_notice"):
            lines.append(f"    ! {res['rulings_notice']}")
        for r in res["dated_rulings"]:
            mark = {"current": "CURRENT", "older": "older, replaced by the current one",
                    "possibly_superseded": "POSSIBLY SUPERSEDED, a newer ruling is not readable here",
                    "related": "related, another subject"}.get(r.get("standing"), "CURRENT" if r.get("newest") else "older")
            lines.append(f"    • {r['date']}  [{mark}]  {r['text']}")
            if r["quote"]:
                lines.append(f'        said: "{r["quote"]}"')
            if r["source"]:
                lines.append(f"        source: {r['source']}")

    if res["flagged_context"]:
        lines.append(f"\n  ⚠ {res['suppressed_count']} retrieved memory contradicts a ruling — held back:")
        for m in res["flagged_context"]:
            lines.append(f"    ✗ [{m['id']}] {m.get('title', '')}")
            lines.append(f"        ↳ {m['ruling_conflict']['message']}")

    lines.append(f"\n  Safe context ({len(res['safe_context'])} memories, no ruling contradicts):")
    for m in res["safe_context"][:8]:
        if m.get("standing") == "history":
            lines.append(f"    ◷ [{m['id']}] HISTORY, not a current claim ({m.get('history_reason', '')}): {m.get('title', '')}")
        else:
            lines.append(f"    ✓ [{m['id']}] {m.get('title', '')}")

    return "\n".join(lines) + "\n"
