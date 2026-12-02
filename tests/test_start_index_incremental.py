"""`helicon start` must not rescan the whole transcript index on every run.

Oscar's index is 1.7 GB and is rewritten every few minutes. A full scan of the
messages table took 6 s for the session count and 12 s for skills, so the start
card hit its 8 s deadline and printed UNAVAILABLE (20 Nov 2026). The card now
keeps facts per transcript file and rereads only files whose indexed mtime moved.
Expected values below are counted by hand from the fixture, not from the code.
"""
import os
import sqlite3

from helicon import start


def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("HELICON_RULINGS_FILE", "")
    for name in ("used", "unused", "later"):
        folder = tmp_path / ".claude" / "skills" / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text("x", encoding="utf-8")
    os.makedirs(tmp_path / ".trace")
    con = sqlite3.connect(tmp_path / ".trace" / "trace.db")
    con.executescript(
        "CREATE TABLE messages (session_id TEXT, session_file TEXT, ts TEXT, text TEXT, is_human INTEGER);"
        "CREATE INDEX idx_msg_source ON messages(session_file);"
        "CREATE INDEX idx_msg_human ON messages(is_human, ts);"
        "CREATE TABLE indexed (session_file TEXT PRIMARY KEY, mtime REAL, warnings TEXT);"
    )
    rows = [
        # session A spans two files (main log and a subagent log): one session.
        ("A", "a.jsonl", "2026-11-01T09:00:00Z", "hello", 1),
        ("A", "a-sub.jsonl", "2026-11-01T09:05:00Z", "Launching skill: used", 0),
        ("B", "b.jsonl", "2026-11-03T10:00:00Z", "plain", 1),
    ]
    con.executemany("INSERT INTO messages VALUES (?,?,?,?,?)", rows)
    # empty.jsonl is indexed but has no messages: it is not a session.
    con.executemany("INSERT INTO indexed VALUES (?,?,'[]')",
                    [("a.jsonl", 1.0), ("a-sub.jsonl", 1.0), ("b.jsonl", 1.0), ("empty.jsonl", 1.0)])
    con.commit()
    con.close()
    return str(tmp_path), tmp_path / ".trace" / "trace.db"


def test_counts_are_exact_and_follow_changes(tmp_path, monkeypatch):
    home, db = _home(tmp_path, monkeypatch)
    index = start.read_index(home)
    assert index["sessions"] == 2 and index["newest"] == "2026-11-03"
    assert start.read_skills(home)["never_opened_names"] == ["later", "unused"]

    con = sqlite3.connect(db)
    # b.jsonl grows and opens a skill; c.jsonl is new; a-sub.jsonl leaves the index.
    con.execute("INSERT INTO messages VALUES ('B','b.jsonl','2026-11-04T08:00:00Z','Launching skill: later',0)")
    con.execute("UPDATE indexed SET mtime=2.0 WHERE session_file='b.jsonl'")
    con.execute("INSERT INTO messages VALUES ('C','c.jsonl','2026-11-05T08:00:00Z','x',1)")
    con.execute("INSERT INTO indexed VALUES ('c.jsonl', 1.0, '[]')")
    con.execute("DELETE FROM messages WHERE session_file='a-sub.jsonl'")
    con.execute("DELETE FROM indexed WHERE session_file='a-sub.jsonl'")
    con.commit()
    con.close()
    index = start.read_index(home)
    assert index["sessions"] == 3 and index["newest"] == "2026-11-05"
    assert start.read_skills(home)["never_opened_names"] == ["unused", "used"]


def test_a_second_start_reads_only_changed_files(tmp_path, monkeypatch):
    home, db = _home(tmp_path, monkeypatch)
    start.read_index(home)
    start.read_skills(home)
    con = sqlite3.connect(db)
    con.execute("INSERT INTO messages VALUES ('D','d.jsonl','2026-11-06T08:00:00Z','x',1)")
    con.execute("INSERT INTO indexed VALUES ('d.jsonl', 1.0, '[]')")
    con.commit()
    con.close()

    seen = []
    real_connect = sqlite3.connect

    def spy(*a, **k):
        c = real_connect(*a, **k)
        c.set_trace_callback(seen.append)
        return c

    monkeypatch.setattr(start.sqlite3, "connect", spy)
    assert start.read_index(home)["sessions"] == 3
    start.read_skills(home)
    whole_table = [s for s in seen if "FROM messages" in s and "session_file" not in s
                   and "is_human" not in s]
    assert whole_table == [], whole_table
    per_file = [s for s in seen if "FROM messages" in s and "session_file" in s]
    assert all("d.jsonl" in s for s in per_file), per_file
