"""A recorded rename must answer the question, not just reject old-name writes."""
import sqlite3

from helicon.aliases import add_alias
from helicon.db import init_db
from helicon.retrieve_guard import guarded_context, format_guarded_context


def store(tmp_path):
    path = str(tmp_path / 'rename.db')
    init_db(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    add_alias(conn, 'RELAY', 'FAVOUR', '2026-07-02', 'Oscar renamed the project')
    return conn


def test_ask_returns_the_recorded_current_name(tmp_path, monkeypatch):
    monkeypatch.setenv('HELICON_RULINGS_FILE', '')
    conn = store(tmp_path)
    result = guarded_context(conn, 'What is the current name of RELAY?')
    answers = [a for a in result['trusted_answer'] if a.get('kind') == 'rename']
    assert len(answers) == 1
    assert answers[0]['topic'] == 'RELAY name'
    assert answers[0]['answer'] == 'FAVOUR'
    assert answers[0]['resolved_at'] == '2026-07-02'
    assert 'alias #' in format_guarded_context(result)
    assert conn.execute('SELECT COUNT(*) FROM entity_aliases').fetchone()[0] == 1


def test_alias_is_not_a_match_inside_the_word_relayed(tmp_path, monkeypatch):
    monkeypatch.setenv('HELICON_RULINGS_FILE', '')
    assert not guarded_context(store(tmp_path), 'Who relayed the message?')['trusted_answer']


def test_later_rename_and_chain_use_the_final_name(tmp_path, monkeypatch):
    monkeypatch.setenv('HELICON_RULINGS_FILE', '')
    conn = store(tmp_path)
    add_alias(conn, 'RELAY', 'Earlier name', '2026-06-01')
    add_alias(conn, 'FAVOUR', 'Final name', '2026-10-28')
    result = guarded_context(conn, 'What is RELAY called now?')
    assert [a['answer'] for a in result['trusted_answer']] == ['Final name']
    terminal = conn.execute("SELECT id FROM entity_aliases WHERE old_name='FAVOUR'").fetchone()[0]
    assert result['trusted_answer'][0]['ruling_id'] == terminal
    assert result['trusted_answer'][0]['resolved_at'] == '2026-10-28'


def test_name_question_does_not_label_a_relayed_message_as_current(tmp_path, monkeypatch):
    import json
    log = tmp_path / 'rulings.jsonl'
    log.write_text(json.dumps({'ts': '2026-10-22', 'text': 'Remote Control message relayed: continue the night run.'}) + '\n')
    monkeypatch.setenv('HELICON_RULINGS_FILE', str(log))
    result = guarded_context(store(tmp_path), 'What is the current name of RELAY?')
    assert all(r['standing'] != 'current' for r in result['dated_rulings'])


def test_short_question_also_demotes_relayed_messages(tmp_path, monkeypatch):
    import json
    log = tmp_path / 'rulings.jsonl'
    log.write_text(json.dumps({'ts': '2026-10-22', 'text': 'Remote Control message relayed: continue the night run.'}) + '\n')
    monkeypatch.setenv('HELICON_RULINGS_FILE', str(log))
    result = guarded_context(store(tmp_path), 'What is RELAY?')
    assert result['trusted_answer'][0]['answer'] == 'FAVOUR'
    assert all(r['standing'] != 'current' for r in result['dated_rulings'])


def test_intermediate_rename_record_remains_relevant(tmp_path, monkeypatch):
    import json
    log = tmp_path / 'rulings.jsonl'
    log.write_text(json.dumps({'ts': '2026-10-28', 'text': 'FAVOUR is renamed Final name.'}) + '\n')
    monkeypatch.setenv('HELICON_RULINGS_FILE', str(log))
    conn = store(tmp_path)
    add_alias(conn, 'FAVOUR', 'Final name', '2026-10-28')
    result = guarded_context(conn, 'What is the current name of RELAY?')
    assert result['trusted_answer'][0]['answer'] == 'Final name'
    assert result['dated_rulings'][0]['standing'] == 'current'


def test_alias_cycle_does_not_invent_a_current_name(tmp_path, monkeypatch):
    monkeypatch.setenv('HELICON_RULINGS_FILE', '')
    conn = store(tmp_path)
    add_alias(conn, 'FAVOUR', 'RELAY', '2026-10-28')
    assert not guarded_context(conn, 'What is RELAY called now?')['trusted_answer']


def test_shipping_question_keeps_its_dated_context(tmp_path, monkeypatch):
    import json
    log = tmp_path / 'rulings.jsonl'
    log.write_text(json.dumps({'ts': '2026-10-28', 'text': 'The release ships on Friday.'}) + '\n')
    monkeypatch.setenv('HELICON_RULINGS_FILE', str(log))
    result = guarded_context(store(tmp_path), 'When does RELAY ship?')
    assert result['trusted_answer'][0]['answer'] == 'FAVOUR'
    assert result['dated_rulings'][0]['standing'] == 'current'


def test_plain_human_rename_statement_stays_current(tmp_path, monkeypatch):
    import json
    log = tmp_path / 'rulings.jsonl'
    log.write_text(json.dumps({'ts': '2026-10-28', 'text': 'RELAY is now FAVOUR.'}) + '\n')
    monkeypatch.setenv('HELICON_RULINGS_FILE', str(log))
    result = guarded_context(store(tmp_path), 'What is the current name of RELAY?')
    assert result['dated_rulings'][0]['standing'] == 'current'
