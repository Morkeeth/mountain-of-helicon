"""Open rows beside their newest ruling. Every fixture is synthetic.

Pins:
- a checkbox file gives its unticked rows; a ticked row is not open
- a file with an OPEN heading gives the items under that heading only
- a row is paired with the NEWEST ruling that names its id, by the tasks
  field or by the id in the ruling's text
- a private ruling, or one with no private flag, is counted and not shown
- a row with no id is left out, and a row with no ruling is counted
"""
import json

from helicon import open_rows


def _log(tmp_path, rows):
    path = tmp_path / "rulings.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return str(path)


RULINGS = [
    {"ts": "2026-11-01T10:00:00+00:00", "private": False, "tasks": ["KITE-LAUNCH-2026-12-05"],
     "text": "Kite launch is due 5 Dec."},
    {"ts": "2026-11-20T10:00:00+00:00", "private": False, "tasks": [],
     "text": "The launch moved to 12 Dec. Row KITE-LAUNCH-2026-12-05 still says 5 Dec."},
    {"ts": "2026-11-21T10:00:00+00:00", "private": True, "tasks": ["POT-KILN-1"],
     "text": "Kiln booking is private."},
    {"ts": "2026-11-22T10:00:00+00:00", "tasks": ["REEL-CUT-2"],
     "text": "Reel cut has no private flag."},
]


def test_checkbox_file_and_newest_ruling(tmp_path):
    todo = tmp_path / "todo.md"
    todo.write_text(
        "# Tasks\n"
        "- [ ] **Launch the kite by 5 Dec.** id `KITE-LAUNCH-2026-12-05`\n"
        "- [x] **Done thing.** id `DONE-THING-1`\n"
        "- [ ] **Book the kiln.** id `POT-KILN-1`\n"
        "- [ ] **Cut the reel.** id `REEL-CUT-2`\n"
        "- [ ] **Sweep the shed.** id `SHED-SWEEP-3`\n"
        "- [ ] a row with no id\n")
    config = {"rows": {"files": [str(todo)]},
              "lookup": {"rulings": [_log(tmp_path, RULINGS)]}}
    rep = open_rows.report(config)
    by_id = {r["id"]: r for r in rep["rows"]}
    assert set(by_id) == {"KITE-LAUNCH-2026-12-05", "POT-KILN-1", "REEL-CUT-2", "SHED-SWEEP-3"}
    kite = by_id["KITE-LAUNCH-2026-12-05"]
    assert kite["rulings"] == 2 and "12 Dec" in kite["ruling"]["text"]
    assert by_id["POT-KILN-1"]["hidden"] and by_id["POT-KILN-1"]["ruling"] is None
    assert by_id["REEL-CUT-2"]["hidden"]
    assert rep["open"] == 4 and rep["with_ruling"] == 1
    assert rep["hidden"] == 2 and rep["no_ruling"] == 1
    text = open_rows.render(rep)
    assert "12 Dec" in text and "private" in text and "Kiln booking" not in text


def test_open_heading_section(tmp_path):
    state = tmp_path / "STATE.md"
    state.write_text(
        "## State\n### CLOSED\n- **OLD-ROW-1** · old · **DONE**\n"
        "### OPEN\n- **KITE-LAUNCH-2026-12-05** · Launch the kite · owner a\n"
        "  - next: see BRIEF-KITE-9\n"
        "### RULINGS\n- 2026-11-20: mentions SHED-SWEEP-3\n")
    rows = open_rows.read_rows(str(state))
    assert [r["id"] for r in rows] == ["KITE-LAUNCH-2026-12-05"]


def test_no_file_configured_says_so():
    assert "no task file is configured" in open_rows.render(open_rows.report({}))
