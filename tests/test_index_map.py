import json
import os
import time

from helicon import index_map


def _cfg(tmp_path, **extra):
    vault = tmp_path / "vault"
    (vault / "Media").mkdir(parents=True)
    (vault / "Media" / "MEDIA-INDEX.md").write_text("# hub\n")
    (vault / "Secret").mkdir()
    (vault / "Secret" / "secret-index.md").write_text("# private hub\n")
    mem = tmp_path / "projects"
    (mem / "main" / "memory").mkdir(parents=True)
    (mem / "main" / "memory" / "MEMORY.md").write_text("map\n")
    cfg = {
        "map_out": str(tmp_path / "MAP.md"),
        "scan_roots": [{"path": str(vault), "depth": 3}],
        "hubs": [
            {"area": "Media", "hub": str(vault / "Media" / "MEDIA-INDEX.md"), "max_age_days": 7},
            {"area": "Private", "hub": str(vault / "Secret" / "secret-index.md"), "private": True},
        ],
        "memory_root": str(mem),
        "main_memory": str(mem / "main" / "memory"),
    }
    cfg.update(extra)
    p = tmp_path / "hubs.json"
    p.write_text(json.dumps(cfg))
    return p, vault, mem


def test_clean_setup_is_green(tmp_path):
    p, _, _ = _cfg(tmp_path)
    assert index_map.main(["--config", str(p), "--check"]) == 0


def test_planted_duplicate_turns_red(tmp_path):
    p, vault, _ = _cfg(tmp_path)
    (vault / "Media" / "FOOTAGE-INDEX.md").write_text("# a second index nobody listed\n")
    result = index_map.check(index_map.load_config(p))
    assert result["status"] == "RED"
    assert any("FOOTAGE-INDEX.md" in u for u in result["unlisted"])
    assert index_map.main(["--config", str(p), "--check"]) == 1


def test_dated_snapshot_is_history_not_a_duplicate(tmp_path):
    p, vault, _ = _cfg(tmp_path)
    (vault / "Media" / "2026-11-08").mkdir()
    (vault / "Media" / "2026-11-08" / "FOOTAGE-INDEX.md").write_text("snapshot\n")
    assert index_map.check(index_map.load_config(p))["status"] == "GREEN"


def test_stale_hub_and_pending_stub_turn_red(tmp_path):
    p, vault, _ = _cfg(tmp_path)
    hub = vault / "Media" / "MEDIA-INDEX.md"
    old = time.time() - 30 * 86400
    os.utime(hub, (old, old))
    copy = vault / "old-registry.md"
    copy.write_text("# stale copy\n")
    cfg = index_map.load_config(p)
    cfg["retire"] = [{"path": str(copy), "hub": "Media"}]
    result = index_map.check(cfg)
    assert any("stale" in r for r in result["red"])
    assert result["pending_stubs"] == [str(copy)]
    copy.write_text("HELICON-STUB: moved, see the Media hub\n")
    assert index_map.check(cfg)["pending_stubs"] == []


def test_side_memory_turns_red_unless_linked(tmp_path):
    p, _, mem = _cfg(tmp_path)
    side = mem / "run-folder" / "memory"
    side.mkdir(parents=True)
    (side / "a-rule.md").write_text("rule\n")
    assert index_map.check(index_map.load_config(p))["side_memories"]
    (side / "a-rule.md").unlink()
    side.rmdir()
    side.symlink_to(mem / "main" / "memory")
    assert not index_map.check(index_map.load_config(p))["side_memories"]


def test_private_hub_path_never_on_the_map(tmp_path):
    p, _, _ = _cfg(tmp_path)
    index_map.main(["--config", str(p), "--write"])
    text = (tmp_path / "MAP.md").read_text()
    assert "Secret" not in text and "secret-index" not in text
    assert "private (path kept off this map)" in text


def test_the_map_itself_is_not_a_duplicate(tmp_path):
    p, vault, _ = _cfg(tmp_path)
    cfg = index_map.load_config(p)
    cfg["map_out"] = str(vault / "MAP.md")
    (vault / "MAP.md").write_text("# MAP\n")
    assert index_map.check(cfg)["status"] == "GREEN"


def test_history_pattern_counts_not_unlisted(tmp_path):
    p, vault, _ = _cfg(tmp_path)
    dated = vault / "Media" / "snapshots" / "nov-export"
    dated.mkdir(parents=True)
    (dated / "FOOTAGE-INDEX.md").write_text("dated snapshot\n")
    cfg = index_map.load_config(p)
    cfg["history"] = [r"snapshots/"]
    p.write_text(json.dumps(cfg))
    result = index_map.check(cfg)
    assert result["status"] == "GREEN"
    assert result["history_count"] == 1
    assert not result["unlisted"]


def test_unlisted_handbook_turns_red(tmp_path):
    p, vault, _ = _cfg(tmp_path)
    (vault / "Media" / "X-HANDBOOK.md").write_text("# handbook\n")
    result = index_map.check(index_map.load_config(p))
    assert result["status"] == "RED"
    assert any("X-HANDBOOK.md" in u for u in result["unlisted"])


def test_line_prints_one_map_line(tmp_path, capsys):
    p, _, _ = _cfg(tmp_path)
    assert index_map.main(["--config", str(p), "--line"]) == 0
    lines = [ln for ln in capsys.readouterr().out.strip().splitlines() if ln]
    assert len(lines) == 1
    assert lines[0].startswith("MAP ")


def test_project_rows_and_unmapped_project(tmp_path):
    p, vault, _ = _cfg(tmp_path)
    code = tmp_path / "code"
    (code / "alpha").mkdir(parents=True)
    (code / "alpha" / "LOCKED.md").write_text("design\n")
    src = tmp_path / "overrides.json"
    src.write_text(json.dumps({"_comment": "x", "alpha": {"product": "Alpha"}, "ghost": {"what": "no trace"},
                               "gone": {"status": "CANCELLED"}}))
    cfg = index_map.load_config(p)
    cfg["projects"] = {"source": str(src), "code_root": str(code), "pages_root": str(vault)}
    result = index_map.check(cfg)
    rows = {r["project"]: r for r in result["projects"]}
    assert set(rows) == {"Alpha", "ghost"}
    assert rows["Alpha"]["locked"] and rows["Alpha"]["state"] == "OK"
    assert rows["ghost"]["state"] == "UNMAPPED"
    assert any("projects with no repo" in r for r in result["red"])
