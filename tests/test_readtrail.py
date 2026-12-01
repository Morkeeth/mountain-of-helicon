"""Read trail (PRD slice 1, measures M2 and M3).

The question under test: when Helicon hands a page to an agent, did the agent
use it? A handed page counts as used only when the same session opens it, or
cites its path, AFTER it was handed. A handed page the agent never touches
does not count. A page opened before it was handed does not count either:
the agent found it on its own, so Helicon earned nothing.

Ground truth is written into the synthetic transcripts below by hand. Nothing
here comes from the function under test, and no real path or transcript line
is in this file.
"""
import json

from helicon import readtrail

HOME = "/fakehome"
VAULT = HOME + "/vault"
ROOTS = readtrail.Roots(home=HOME, vaults=[VAULT], memory=HOME + "/.claude/memory")

CUBES = {
    "gc_alpha": VAULT + "/notes/alpha.md",   # handed, then opened  -> used
    "gc_beta": VAULT + "/notes/beta.md",     # handed, ignored      -> not used
    "gc_gamma": VAULT + "/notes/gamma.md",   # opened BEFORE handed -> not used
    "gc_delta": VAULT + "/notes/delta.md",   # handed, then sed     -> used
    "gc_zeta": VAULT + "/notes/zeta.md",     # handed, then cited   -> used
    "gc_eta": VAULT + "/notes/eta.md",       # handed, id cited     -> used
}

ASK_OUT = (
    '\n  Guarded retrieve for: "x"\n\n  Safe context (2 memories, no ruling contradicts):\n'
    "    ✓ [gc_alpha] Alpha\n    ✓ [gc_beta] Beta\n"
)


def _w(path, rows):
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return path


def _claude(tmp_path):
    rows = [
        {"type": "attachment", "timestamp": "2026-11-20T10:00:00Z", "cwd": HOME,
         "attachment": {"type": "instructions", "files": [{"path": HOME + "/.claude/CLAUDE.md"}]}},
        {"type": "assistant", "timestamp": "2026-11-20T10:00:01Z", "cwd": HOME,
         "message": {"content": [{"type": "tool_use", "id": "t1", "name": "Bash",
                                  "input": {"command": "helicon ask 'x'"}}]}},
        {"type": "user", "timestamp": "2026-11-20T10:00:02Z",
         "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "content": ASK_OUT}]}},
        {"type": "attachment", "timestamp": "2026-11-20T10:00:03Z",
         "attachment": {"type": "hook_additional_context", "content": [
             "## Helicon: the page for this prompt\nZeta § Top, " + VAULT + "/notes/zeta.md:12\nexcerpt"]}},
        {"type": "assistant", "timestamp": "2026-11-20T10:00:04Z", "cwd": HOME,
         "message": {"content": [{"type": "tool_use", "id": "t2", "name": "Read",
                                  "input": {"file_path": VAULT + "/notes/alpha.md"}}]}},
        {"type": "assistant", "timestamp": "2026-11-20T10:00:05Z",
         "message": {"content": [{"type": "text", "text": "Per notes/zeta.md the rule holds."}]}},
    ]
    return _w(tmp_path / "claude-s1.jsonl", rows)


def _codex(tmp_path):
    def done(ts, cmd, out=""):
        return {"type": "event_msg", "timestamp": ts, "payload": {"type": "item_completed", "item": {
            "type": "CommandExecution", "command": ["/bin/zsh", "-lc", cmd], "cwd": "file://" + VAULT,
            "aggregated_output": out}}}
    rows = [
        {"type": "session_meta", "timestamp": "2026-11-21T09:00:00Z", "payload": {"id": "cx1", "cwd": VAULT}},
        done("2026-11-21T09:00:01Z", "cat notes/gamma.md"),
        done("2026-11-21T09:00:02Z", "helicon ask 'y'",
             '\n  Guarded retrieve for: "y"\n    ✓ [gc_gamma] Gamma\n    ✓ [gc_delta] Delta\n    ✓ [gc_eta] Eta\n'),
        done("2026-11-21T09:00:03Z", "sed -n '1,40p' " + VAULT + "/notes/delta.md"),
        done("2026-11-21T09:00:04Z", "cat > notes/written.md <<'EOF'\nhi\nEOF"),
        done("2026-11-21T09:00:05Z", "helicon show gc_eta"),
        done("2026-11-21T09:00:06Z", "cat notes/real.md 2>/dev/null | head -5"),
    ]
    return _w(tmp_path / "codex-s1.jsonl", rows)


def _used(handed):
    return {h["page"]: h["used"] for h in handed}


def test_opened_suggestion_counts_as_used_and_ignored_one_does_not(tmp_path):
    s = readtrail.parse_claude(_claude(tmp_path), ROOTS, CUBES.get)
    used = _used(s["handed"])
    assert used.get("vault/notes/alpha.md") is True     # handed then opened
    assert used.get("vault/notes/beta.md") is False     # handed, ignored
    assert used.get("vault/notes/zeta.md") is True      # handed by the hook, then cited
    assert "vault/notes/alpha.md" in s["opened"]
    assert "~/.claude/CLAUDE.md" in s["loaded"]


def test_codex_open_before_hand_does_not_count(tmp_path):
    s = readtrail.parse_codex(_codex(tmp_path), ROOTS, CUBES.get)
    used = _used(s["handed"])
    assert used.get("vault/notes/gamma.md") is False    # agent found it first
    assert used.get("vault/notes/delta.md") is True     # sed -n after hand
    assert used.get("vault/notes/eta.md") is True       # its id was cited after the hand
    assert "vault/notes/written.md" not in s["opened"]  # a redirect target is a write
    assert "vault/notes/real.md" in s["opened"]
    assert not [p for p in s["opened"] if "dev/null" in p or ">" in p]


def test_m2_share(tmp_path):
    sessions = [readtrail.parse_claude(_claude(tmp_path), ROOTS, CUBES.get),
                readtrail.parse_codex(_codex(tmp_path), ROOTS, CUBES.get)]
    m2 = readtrail.m2_share(sessions)
    assert (m2["used"], m2["handed"]) == (4, 6)


def test_unread_needs_neither_loaded_nor_opened(tmp_path):
    sessions = [readtrail.parse_claude(_claude(tmp_path), ROOTS, CUBES.get)]
    pop = {"vault/notes/alpha.md", "vault/notes/never.md", "~/.claude/CLAUDE.md"}
    assert readtrail.unread(pop, sessions) == {"vault/notes/never.md"}


def test_private_and_career_pages_are_hidden():
    assert readtrail.hidden("vault/04 Personal/journal/2026.md") == "private"
    assert readtrail.hidden("~/Downloads/CVs-20nov/cover-letter.md") == "career"
    assert readtrail.hidden("vault/notes/alpha.md") is None


RULING = ("## Helicon: the current ruling for this prompt\n"
          "2026-11-20: Kiteworks launch is no longer planned. The owner cancelled it.\n"
          "source: panel card kite-1\n(/x/rulings.jsonl:7, matched on: kitework, launch.)")


def _ruling_session(tmp_path, reply):
    rows = [
        {"type": "attachment", "timestamp": "2026-11-20T10:00:00Z",
         "attachment": {"type": "hook_additional_context", "content": [RULING]}},
        {"type": "assistant", "timestamp": "2026-11-20T10:00:05Z",
         "message": {"content": [{"type": "text", "text": reply}]}},
    ]
    return _w(tmp_path / "claude-ruling.jsonl", rows)


def test_handed_ruling_said_back_counts_as_used(tmp_path):
    s = readtrail.parse_claude(_ruling_session(
        tmp_path, "The Kiteworks launch is no longer planned, so I will not schedule it."), ROOTS, CUBES.get)
    hands = [h for h in s["handed"] if h["origin"] == "ruling"]
    assert len(hands) == 1 and hands[0]["used"] is True


def test_handed_ruling_ignored_does_not_count(tmp_path):
    s = readtrail.parse_claude(_ruling_session(
        tmp_path, "I scheduled the launch for Friday."), ROOTS, CUBES.get)
    hands = [h for h in s["handed"] if h["origin"] == "ruling"]
    assert len(hands) == 1 and hands[0]["used"] is False
    assert readtrail.m2_share([s], origin="ruling") == {"used": 0, "handed": 1, "share": 0.0}
