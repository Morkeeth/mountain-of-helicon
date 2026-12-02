import json
import subprocess
import sys

from helicon.setup_rank import rank_setup, render_rank


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def all_rules():
    return """
Owner: one lane owns each assignment.
Each writing agent uses an isolated worktree.
The handoff contains evidence paths and observed state.
Resolve any conflict toward the latest human decision.
Publish or send only with human authorization.
"""


def test_clean_bounded_setup_ranks_a(tmp_path):
    memory = tmp_path / "projects/p/memory"
    write(memory / "MEMORY.md", "- [topic](topic.md)\n")
    write(memory / "topic.md", "current decision")
    write(tmp_path / "CLAUDE.md", all_rules())
    report = rank_setup(tmp_path)
    assert report["rank"]["grade"] == "A"
    assert report["recommendations"] == []
    assert "RANK A" in render_rank(report)


def test_overloaded_setup_gets_the_three_required_recommendations(tmp_path):
    memory = tmp_path / "projects/p/memory"
    write(memory / "MEMORY.md", "# Old index\n")
    for i in range(260):
        write(memory / f"status-{i}.md", "x")
    write(tmp_path / "CLAUDE.md", "Publish only with human authorization.")
    report = rank_setup(tmp_path)
    assert report["rank"]["grade"] == "D"
    assert [item["action"] for item in report["recommendations"]] == [
        "Cut memory", "Rebuild the index", "Create agent-to-agent rules"
    ]
    assert report["dimensions"][1]["evidence"]["note_name_coverage"] == 0.0


def test_json_contract_contains_no_memory_content(tmp_path):
    secret = "do-not-export-this-content"
    write(tmp_path / "memory/MEMORY.md", "- topic.md\n")
    write(tmp_path / "memory/topic.md", secret)
    write(tmp_path / "AGENTS.md", all_rules())
    payload = json.dumps(rank_setup(tmp_path))
    assert secret not in payload
    assert "helicon.setup-rank/1" in payload


def test_reference_backup_is_not_active_setup(tmp_path):
    write(tmp_path / "reference/backup/memory/old.md", "old")
    write(tmp_path / "memory/MEMORY.md", "- live.md\n")
    write(tmp_path / "memory/live.md", "live")
    write(tmp_path / "CLAUDE.md", all_rules())
    report = rank_setup(tmp_path)
    memory = next(item for item in report["dimensions"] if item["id"] == "memory")
    assert memory["evidence"]["notes"] == 1


def test_generated_index_pages_are_indexes_and_only_real_links_are_checked(tmp_path):
    memory = tmp_path / "projects/p/memory"
    write(memory / "MEMORY.md", "See `Some Folder / NOT-A-LOCAL-LINK.md`.\n- [topics](index/topics.md)\n")
    write(memory / "index/topics.md", "- [live](../live.md)\n")
    write(memory / "live.md", "current")
    write(tmp_path / "CLAUDE.md", all_rules())
    report = rank_setup(tmp_path)
    memory_part, index_part, _ = report["dimensions"]
    assert memory_part["evidence"]["notes"] == 1
    assert index_part["evidence"]["indexes"] == 2
    assert index_part["evidence"]["missing_references"] == 0
    assert index_part["evidence"]["note_name_coverage"] == 1.0


def test_cli_is_one_command_and_needs_no_config(tmp_path):
    write(tmp_path / "memory/MEMORY.md", "- live.md\n")
    write(tmp_path / "memory/live.md", "live")
    write(tmp_path / "AGENTS.md", all_rules())
    result = subprocess.run(
        [sys.executable, "-m", "helicon.cli", "rank-setup", str(tmp_path), "--json"],
        text=True,
        capture_output=True,
        check=True,
    )
    report = json.loads(result.stdout)
    assert report["rank"]["grade"] == "A"
    assert report["path"] == str(tmp_path)
