"""Homes: the same rule in two homes, and an item without its label.

Every fixture is synthetic. Pins (PRD slice 2 done-when):
- a planted duplicate rule is caught, with both paths and line numbers
- a correct item is left alone
- a short line, a heading and a code block are not rules
- a memory file with no type, or a type outside the allowed set, is listed
- a private path is counted and never read
"""
from helicon import homes

RULE = "Never push to the main branch before the review card has an answer."


def _config(tmp_path):
    rules = tmp_path / "rules"
    memory = tmp_path / "memory"
    rules.mkdir()
    memory.mkdir()
    (rules / "OUTWARD.md").write_text(f"# Outward\n\n- {RULE}\n- Short line.\n")
    (rules / "KILN.md").write_text(
        "# Kiln\n\nThe kiln is booked on Tuesday and nobody fires glaze before noon.\n"
        "```\nNever push to the main branch before the review card has an answer.\n```\n")
    (memory / "push-rule.md").write_text(
        f"---\nname: push-rule\nmetadata:\n  type: feedback\n---\n\n{RULE}\n")
    (memory / "good.md").write_text(
        "---\nname: good\nmetadata:\n  type: project\n---\n\n"
        "The reel ships after the grade is approved by the editor on Friday.\n")
    (memory / "no-type.md").write_text("---\nname: x\n---\n\nSome note without a type field at all here.\n")
    (memory / "odd-type.md").write_text("---\nname: y\nmetadata:\n  type: diary\n---\n\nAnother note.\n")
    (memory / "MEMORY.md").write_text("# index\n")
    return {"homes": [
        {"name": "rules", "kind": "rule", "paths": [str(rules / "*.md")]},
        {"name": "memory", "kind": "memory", "paths": [str(memory / "*.md")],
         "skip": ["MEMORY.md"], "needs": ["type"],
         "allowed": {"type": ["user", "feedback", "project", "reference"]}},
    ]}


def test_planted_duplicate_is_caught_with_both_places(tmp_path):
    rep = homes.scan(_config(tmp_path))
    assert len(rep["duplicates"]) == 1 and rep["duplicates_across_homes"] == 1
    dup = rep["duplicates"][0]
    assert dup["homes"] == ["memory", "rules"]
    names = sorted(p["path"].rsplit("/", 1)[1] for p in dup["places"])
    assert names == ["OUTWARD.md", "push-rule.md"]
    assert all(p["line"] > 0 for p in dup["places"])


def test_correct_item_and_code_block_are_left_alone(tmp_path):
    rep = homes.scan(_config(tmp_path))
    flagged = {p["path"].rsplit("/", 1)[1] for d in rep["duplicates"] for p in d["places"]}
    assert "good.md" not in flagged and "KILN.md" not in flagged
    assert "good.md" not in {u["path"].rsplit("/", 1)[1] for u in rep["unlabelled"]}


def test_missing_and_unknown_labels_are_listed(tmp_path):
    rep = homes.scan(_config(tmp_path))
    why = {u["path"].rsplit("/", 1)[1]: u["why"] for u in rep["unlabelled"]}
    assert set(why) == {"no-type.md", "odd-type.md"}
    assert "no `type`" in why["no-type.md"] and "diary" in why["odd-type.md"]


def test_private_path_is_counted_not_read(tmp_path):
    cfg = _config(tmp_path)
    private = tmp_path / "journal"
    private.mkdir()
    (private / "day.md").write_text(f"{RULE}\n")
    cfg["homes"].append({"name": "journal", "kind": "note", "paths": [str(private / "*.md")]})
    rep = homes.scan(cfg)
    assert rep["hidden_private_files"] == 1
    assert "day.md" not in homes.render(rep)


def test_a_pointer_stub_is_counted_and_is_not_a_duplicate(tmp_path):
    cfg = _config(tmp_path)
    side = tmp_path / "side" / "memory"
    side.mkdir(parents=True)
    for name in ("a.md", "b.md"):
        (side / name).write_text("HELICON-STUB: this memory lives in the main memory folder.\nRead: ~/main/" + name + "\n")
    cfg["homes"].append({"name": "side", "kind": "memory", "paths": [str(side / "*.md")], "needs": ["type"]})
    rep = homes.scan(cfg)
    assert rep["pointers"] == 2
    assert len(rep["duplicates"]) == 1          # only the planted rule, not the stub line
    assert not [u for u in rep["unlabelled"] if "/side/" in u["path"]]
