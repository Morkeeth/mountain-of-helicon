"""The weekly card. Every fixture is synthetic.

Pins:
- a check that cannot run is "not measured", and is never counted as green
- a red finding gives a decision, and the card asks three at most
- a clean store gives no decision
"""
import json

from helicon import week


def _store(tmp_path, dirty):
    rules = tmp_path / "rules"
    mem_a = tmp_path / "a" / "memory"
    mem_b = tmp_path / "b" / "memory"
    for d in (rules, mem_a, mem_b):
        d.mkdir(parents=True)
    body = "The kiln is booked on Tuesday and nobody fires glaze before noon at all.\n"
    (mem_a / "kiln.md").write_text("---\nmetadata:\n  type: project\n---\n\n" + body)
    todo = tmp_path / "todo.md"
    todo.write_text("- [ ] **Launch the kite.** id `KITE-LAUNCH-1`\n")
    rulings = tmp_path / "rulings.jsonl"
    rows = []
    if dirty:
        (mem_b / "kiln.md").write_text("---\nmetadata:\n  type: project\n---\n\n" + body)
        (mem_a / "loose.md").write_text("A note with no front matter and no type label.\n")
        rows.append({"ts": "2026-11-20T10:00:00+00:00", "private": False,
                     "tasks": ["KITE-LAUNCH-1"], "text": "The kite launch moved to Friday."})
    rulings.write_text("\n".join(json.dumps(r) for r in rows) + ("\n" if rows else ""))
    return {
        "homes": [{"name": "memory", "kind": "memory",
                   "paths": [str(tmp_path / "*" / "memory" / "*.md")], "needs": ["type"]}],
        "rows": {"files": [str(todo)]},
        "lookup": {"rulings": [str(rulings)]},
    }


def _card(tmp_path, dirty):
    return week.collect(_store(tmp_path, dirty), trail_store=str(tmp_path / "none.db"),
                        hubs_config=str(tmp_path / "no-hubs.json"),
                        history=str(tmp_path / "history.jsonl"))


def test_missing_checks_are_not_measured_and_not_green(tmp_path):
    card = _card(tmp_path, dirty=False)
    states = {c["name"]: c["state"] for c in card["checks"]}
    assert states["index map"] == "not measured" and states["read trail"] == "not measured"
    assert card["not_measured"] == 2 and card["green"] == 1 and card["counts"] == 1


def test_clean_store_needs_no_decision(tmp_path):
    card = _card(tmp_path, dirty=False)
    assert card["decisions"] == [] and card["red"] == 0
    assert "No decision is needed" in week.render(card)


def test_red_findings_give_at_most_three_decisions(tmp_path):
    card = _card(tmp_path, dirty=True)
    states = {c["name"]: c["state"] for c in card["checks"]}
    assert states["homes"] == "red" and states["open rows"] == "count"
    assert 1 <= len(card["decisions"]) <= week.MAX_DECISIONS
    assert any("ruling that" in d for d in card["decisions"])
    assert any("two folders" in d for d in card["decisions"])


DAY = 86400


def test_unread_trend_is_red_only_after_two_weekly_rises():
    now = 100 * DAY
    assert week._rising([], 50, now)[0] == "not measured"
    assert week._rising([(now - 7 * DAY, 40)], 50, now)[0] == "not measured"
    past = [(now - 14 * DAY, 30), (now - 7 * DAY, 40)]
    assert week._rising(past, 50, now)[0] == "red"
    assert week._rising(past, 40, now)[0] == "green"
    assert week._rising([(now - 14 * DAY, 45), (now - 7 * DAY, 40)], 50, now)[0] == "green"


def test_readings_a_day_apart_do_not_count_as_weeks():
    now = 100 * DAY
    past = [(now - 2 * DAY, 30), (now - 1 * DAY, 40)]
    assert week._rising(past, 50, now)[0] == "not measured"
