"""The current ruling for a prompt, or nothing. Every fixture is synthetic.

Pins:
- a prompt that names a subject gets the NEWEST ruling on it, not an older one
- a prompt of common words gets nothing
- a prompt that shares only a name with a ruling gets nothing
- private, superseded and excluded rulings are never handed over
- a long paste gets nothing
- the hook is off by default, hands one ruling when on, and never repeats it
"""
import json

import pytest

from helicon import capture, current_ruling as cr
from helicon.db import init_db

ROWS = [
    {"ts": "2026-09-15T10:00:00+00:00", "text": "The team keeps the name Kiteworks."},
    {"ts": "2026-10-01T10:00:00+00:00", "text": "Kiteworks launch is planned for the north meadow in spring."},
    {"ts": "2026-11-20T10:00:00+00:00", "text": "Kiteworks launch is no longer planned. The owner cancelled it."},
    {"ts": "2026-11-21T10:00:00+00:00", "text": "Kiteworks budget stays at the old level.", "value": "superseded"},
    {"ts": "2026-11-22T10:00:00+00:00", "text": "Kiteworks launch moves to the harbour.", "private": True},
    {"ts": "2026-11-23T10:00:00+00:00", "text": "Kiteworks salary bands for the launch crew are fixed."},
    {"ts": "2026-11-10T10:00:00+00:00", "text": "The Pottery shelf holds the glazed vases. Kiteworks uses the top row."},
    {"ts": "2026-11-11T10:00:00+00:00", "text": "Pottery firing runs on Tuesday. The kiln is booked."},
    {"ts": "2026-11-12T10:00:00+00:00", "text": "If the cut looks good, ship the reel. Review comes first."},
    {"ts": "2026-11-13T10:00:00+00:00", "text": "The next step is to make the list shorter and cleaner."},
]


@pytest.fixture
def log(tmp_path):
    path = tmp_path / "rulings.jsonl"
    path.write_text("\n".join(
        json.dumps({"private": False, **r}) for r in ROWS) + "\n")
    return str(path)


@pytest.fixture
def rows(log):
    return cr.load(log, exclude=r"\bsalar\w*")


def test_newest_ruling_on_the_subject_wins(rows):
    hit = cr.pick("is the Kiteworks launch still planned", rows)
    assert hit and "cancelled" in hit["text"]
    assert hit["older_on_subject"] >= 1


def test_private_superseded_and_excluded_rows_are_not_loaded(rows):
    texts = " ".join(r["text"] for r in rows)
    assert "harbour" not in texts and "budget" not in texts and "salary" not in texts


def test_a_ruling_with_no_private_flag_is_not_loaded(tmp_path):
    path = tmp_path / "r.jsonl"
    path.write_text(json.dumps({"ts": "2026-11-01T10:00:00+00:00",
                                "text": "Kiteworks launch is planned."}) + "\n")
    assert cr.load(str(path)) == []


def test_common_words_get_nothing(rows):
    for prompt in ("this looks good, ship it", "what should we do next",
                   "make it shorter and cleaner", "ok", "yes do it"):
        assert cr.pick(prompt, rows) is None, prompt


def test_a_shared_name_alone_is_not_a_subject(rows):
    assert cr.pick("Kiteworks invoice template colours", rows) is None


def test_long_paste_and_excluded_prompt_get_nothing(rows):
    assert cr.pick("Kiteworks launch " * 30, rows) is None
    cfg = {"exclude_text": r"\bsalar\w*"}
    assert cr.pick("Kiteworks launch crew salary", rows, cfg) is None


def test_replay_cutoff_hides_later_rulings(log):
    past = cr.load(log, before="2026-11-01")
    hit = cr.pick("is the Kiteworks launch still planned", past)
    assert hit and "north meadow" in hit["text"]


def _config(tmp_path, log, enabled):
    return {"db_path": str(tmp_path / "store.db"),
            "lookup": {"enabled": False, "rulings": [log],
                       "exclude_text": r"\bsalar\w*",
                       "current_ruling": {"enabled": enabled}}}


def test_hook_is_off_by_default(tmp_path, log):
    conn = init_db(str(tmp_path / "store.db"))
    config = {"db_path": str(tmp_path / "store.db"),
              "lookup": {"enabled": False, "rulings": [log]}}
    assert capture.hook_current_ruling(
        conn, str(tmp_path), "s1", "is the Kiteworks launch still planned", config) is None


def test_hook_hands_one_ruling_once_per_session(tmp_path, log):
    conn = init_db(str(tmp_path / "store.db"))
    config = _config(tmp_path, log, True)
    ask = "is the Kiteworks launch still planned"
    first = capture.hook_current_ruling(conn, str(tmp_path), "s1", ask, config)
    assert first and "cancelled" in first and "Check the object" in first
    assert capture.hook_current_ruling(conn, str(tmp_path), "s1", ask, config) is None
    assert capture.hook_current_ruling(conn, str(tmp_path), "s2", ask, config)
    assert capture.hook_current_ruling(conn, str(tmp_path), "s3", "yes do it", config) is None


def test_hook_hands_nothing_in_a_lane_only_folder(tmp_path, log):
    conn = init_db(str(tmp_path / "store.db"))
    config = _config(tmp_path, log, True)
    ask = "is the Kiteworks launch still planned"
    lane = tmp_path / "lane"; lane.mkdir()
    (lane / ".lane-only").write_text("project: kite\n")
    assert capture.hook_current_ruling(conn, str(lane), "l1", ask, config) is None
    for name, body in (("empty", ""), ("big", "x" * 2500)):
        d = tmp_path / name; d.mkdir(); (d / ".lane-only").write_text(body)
        assert capture.hook_current_ruling(conn, str(d), "l-" + name, ask, config)
    linked = tmp_path / "linked"; linked.mkdir()
    (linked / ".lane-only").symlink_to(lane / ".lane-only")
    assert capture.hook_current_ruling(conn, str(linked), "l-link", ask, config)
