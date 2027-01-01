"""Index tests — exercise both the fake mod root and the real one when available."""

from __future__ import annotations

import gc
import logging
import re
from pathlib import Path

import pytest

from md_mcp.indexes import (
    FocusIndex,
    GenericTxtIndex,
    IdeaIndex,
    LocalisationIndex,
    ScriptedEffectIndex,
    ScriptedTriggerIndex,
)
from md_mcp.indexes.base import (
    FileSig,
    IndexCache,
    _parser_dispatch,
    collect_files,
    file_signature,
    parse_files,
    resolve_root,
    signatures_for,
)
from md_mcp.indexes.localisation import _parse_loc_worker
from tests.support.indexes import force_refresh, write_loc
from tests.support.real_mod import script_file

_DUP_IDEA = "ideas = {\n\tcountry = {\n\t\tTST_dup = { picture = generic_idea }\n\t}\n}\n"
_DUP_IDEA_3WAY = "ideas = {\n\tcountry = {\n\t\tTST_dup3 = { picture = generic_idea }\n\t}\n}\n"
_DUP_IDEA_SAME_FILE = (
    "ideas = {\n"
    "\tcountry = {\n"
    "\t\tTST_dup_same_file = { picture = generic_idea }\n"
    "\t\tTST_dup_same_file = { picture = generic_idea }\n"
    "\t}\n"
    "}\n"
)
_DUP_TWO_KEYS = (
    "ideas = {\n"
    "\tcountry = {\n"
    "\t\tTST_dup_x = { picture = generic_idea }\n"
    "\t\tTST_dup_y = { picture = generic_idea }\n"
    "\t}\n"
    "}\n"
)


def _parse_tuple_index_file(
    abs_path: str, relpath: str, close_blocks_at_eof: bool = False
) -> list[dict]:
    return [{"lang": "en", "key": Path(abs_path).read_text(encoding="utf-8").strip()}]


class _TupleIndex(GenericTxtIndex):
    cache_name = "tuple"
    subdirs = ("common/first", "common/second")
    patterns = ("*.txt", "*.yml")
    primary_key = ("lang", "key")
    parser_fn = staticmethod(_parse_tuple_index_file)


def test_generic_index_collects_multiple_dirs_patterns_and_tuple_keys(tmp_path, cache_dir):
    root = tmp_path / "TupleMod"
    first = root / "common" / "first"
    second = root / "common" / "second"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    first_file = first / "first.txt"
    first_file.write_text("first", encoding="utf-8")
    (second / "second.yml").write_text("second", encoding="utf-8")
    (first / "ignored.json").write_text("ignored", encoding="utf-8")

    index = _TupleIndex(root, cache_dir, include_vanilla=False)
    index.ensure_fresh()

    assert index.list_files() == ["common/first/first.txt", "common/second/second.yml"]
    assert index.list_keys() == [("en", "first"), ("en", "second")]
    second_record = index.resolve(("en", "second"))
    assert second_record is not None
    assert second_record["file"] == "common/second/second.yml"

    first_file.write_text("updated", encoding="utf-8")
    index._stale_check.force_next()
    index.ensure_fresh()
    assert index.resolve(("en", "first")) is None
    updated_record = index.resolve(("en", "updated"))
    assert updated_record is not None
    assert updated_record["file"] == "common/first/first.txt"


def test_focus_index_builds_from_fixture(fake_mod_root, cache_dir):
    fi = FocusIndex(fake_mod_root, cache_dir)
    fi.ensure_fresh()

    ids = fi.list_keys()
    assert "TST_root" in ids
    assert "TST_branch_a" in ids
    assert "TST_branch_b" in ids
    assert "TST_shared" in ids


def test_focus_index_resolve_returns_path_and_line(fake_mod_root, cache_dir):
    fi = FocusIndex(fake_mod_root, cache_dir)
    rec = fi.resolve("TST_root")
    assert rec is not None
    assert rec["file"] == "common/national_focus/test.txt"
    assert rec["kind"] == "focus_tree"
    assert rec["line"] is not None and rec["line"] > 0


def test_focus_index_submod_precedence_and_relative_dedupe(fake_mod_root, tmp_path):
    submod = tmp_path / "SubmodOverlay"
    focus_dir = submod / "common" / "national_focus"
    focus_dir.mkdir(parents=True)
    (focus_dir / "test.txt").write_text(
        "focus_tree = {\n    focus = { id = TST_root }\n    focus = { id = TST_overlay_only }\n}\n",
        encoding="utf-8",
    )

    index = FocusIndex(
        fake_mod_root,
        tmp_path / "cache",
        **{"submod_root": submod, "include_vanilla": False},
    )
    index.ensure_fresh()

    assert index.list_files() == ["common/national_focus/test.txt"]
    overlay = index.resolve("TST_root")
    assert overlay is not None
    assert overlay["file"] == "common/national_focus/test.txt"
    assert index.resolve("TST_overlay_only") is not None
    assert index.resolve("TST_branch_a") is None


def test_focus_index_warm_path_is_noop(fake_mod_root, cache_dir):
    fi = FocusIndex(fake_mod_root, cache_dir)
    fi.ensure_fresh()
    files_before = fi.list_files()

    # Force a re-check; nothing changed, so the in-memory state should remain.
    fi._stale_check.force_next()
    fi.ensure_fresh()
    assert fi.list_files() == files_before


def test_focus_index_cache_persisted(fake_mod_root, cache_dir):
    fi = FocusIndex(fake_mod_root, cache_dir)
    fi.ensure_fresh()
    # The current schema version and parser generation own the persisted cache.
    assert (fi._cache.manifest_path).exists()
    assert (fi._cache.data_path).exists()

    # Second instance reads cache + ensures freshness; no exception, matching ids.
    fi2 = FocusIndex(fake_mod_root, cache_dir)
    fi2.ensure_fresh()
    assert sorted(fi2.list_keys()) == sorted(fi.list_keys())


@pytest.mark.parametrize(
    "sig",
    [
        FileSig(mtime_ns=7, size=3),
        FileSig(mtime_ns=0, size=0),
        FileSig(mtime_ns=-1, size=5),
        FileSig(mtime_ns=5, size=-1),
    ],
)
def test_load_manifest_round_trips(cache_dir, sig):
    cache = IndexCache(cache_dir, "focus", 2)
    cache.save_manifest({"a.txt": sig})
    assert cache.load_manifest() == {"a.txt": sig}


@pytest.mark.parametrize(
    "payload",
    [
        '{"a.txt": null}',
        '{"a.txt": []}',
        '{"a.txt": [1]}',
        '{"a.txt": ["x", 1]}',
        '{"a.txt": [null, 1]}',
        '{"a.txt": {"mtime_ns": 1, "size": 2}}',
        '{"a.txt": 12}',
        '{"a.txt": [true, 1]}',
        '{"a.txt": [1, false]}',
        '{"a.txt": [1.5, 5]}',
        '{"good.txt": [1, 2], "bad.txt": null}',
        '["a.txt"]',
        '"a.txt"',
        "null",
        "not json at all",
    ],
)
def test_load_manifest_rejects_malformed(cache_dir, payload):
    cache = IndexCache(cache_dir, "focus", 2)
    cache.dir.mkdir(parents=True)
    cache.manifest_path.write_text(payload, encoding="utf-8")
    assert cache.load_manifest() is None


def test_focus_index_rebuilds_on_shape_corrupt_manifest(fake_mod_root, cache_dir):
    fi = FocusIndex(fake_mod_root, cache_dir)
    fi.ensure_fresh()
    ids = sorted(fi.list_keys())
    assert ids

    manifest = fi._cache.manifest_path
    data = fi._cache.data_path
    manifest.write_text(
        '{"common/national_focus/test.txt": {"mtime_ns": 1, "size": 2}}',
        encoding="utf-8",
    )
    data.write_text('{"files": {}}', encoding="utf-8")

    fi2 = FocusIndex(fake_mod_root, cache_dir)
    fi2.ensure_fresh()
    assert sorted(fi2.list_keys()) == ids


def test_load_manifest_unreadable_returns_none(cache_dir, monkeypatch):
    cache = IndexCache(cache_dir, "focus", 2)
    cache.save_manifest({"a.txt": FileSig(mtime_ns=7, size=3)})
    import builtins

    real_open = builtins.open

    def _raising_open(path, *args, **kwargs):
        if str(path).endswith("focus.manifest.json"):
            raise OSError("denied")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _raising_open)
    assert cache.load_manifest() is None


def test_load_data_round_trips(cache_dir):
    cache = IndexCache(cache_dir, "focus", 2)
    payload = {"files": {"a.txt": [{"id": "x"}]}}
    cache.save_data(payload)
    assert cache.load_data() == payload


def test_load_data_unreadable_returns_none(cache_dir, monkeypatch):
    cache = IndexCache(cache_dir, "focus", 2)
    cache.save_data({"files": {}})
    import builtins

    real_open = builtins.open

    def _raising_open(path, *args, **kwargs):
        if str(path).endswith("focus.data.json"):
            raise OSError("denied")
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _raising_open)
    assert cache.load_data() is None


def test_load_data_rejects_malformed(cache_dir):
    cache = IndexCache(cache_dir, "focus", 2)
    cache.dir.mkdir(parents=True)
    cache.data_path.write_text("not json at all", encoding="utf-8")
    assert cache.load_data() is None


def test_focus_index_reports_parse_errors_from_parallel_build(
    fake_mod_root, cache_dir, monkeypatch
):
    monkeypatch.delenv("MD_MCP_SERIAL_PARSE", raising=False)
    focus_dir = fake_mod_root / "common" / "national_focus"
    for number in range(3):
        (focus_dir / f"parallel_{number}.txt").write_text(
            f"focus_tree = {{ focus = {{ id = TST_parallel_{number} }} }}", encoding="utf-8"
        )
    (focus_dir / "parallel_broken.txt").write_text(
        "focus_tree = { focus = { id = TST_broken x = {{{", encoding="utf-8"
    )

    index = FocusIndex(fake_mod_root, cache_dir)
    index.ensure_fresh()

    errors = index.parse_errors()
    assert errors[0]["file"] == "common/national_focus/parallel_broken.txt"
    assert errors[0]["error"].startswith("parse failed:")


def test_loc_index_extracts_keys_and_values(fake_mod_root, cache_dir):
    li = LocalisationIndex(fake_mod_root, cache_dir)
    li.ensure_fresh()

    r = li.resolve("TST_root")
    assert r is not None
    assert r["value"] == "The Root Focus"
    assert r["lang"] == "en"
    assert r["file"].endswith("test_l_english.yml")
    assert r["line"] is not None


def test_loc_index_handles_embedded_quotes(fake_mod_root, cache_dir):
    li = LocalisationIndex(fake_mod_root, cache_dir)
    r = li.resolve("TST_with_quote")
    assert r is not None
    assert r["value"] == 'He called it "important"'


def test_loc_index_suppresses_duplicate_warnings_but_keeps_last_write_wins(
    tmp_path, cache_dir, caplog
):
    root = tmp_path / "DuplicateLocMod"
    loc_dir = root / "localisation" / "english"
    loc_dir.mkdir(parents=True)
    content = 'l_english:\n TST_duplicate_loc: "Value"\n'
    (loc_dir / "a_l_english.yml").write_text(content, encoding="utf-8")
    (loc_dir / "b_l_english.yml").write_text(content, encoding="utf-8")

    li = LocalisationIndex(root, cache_dir, include_vanilla=False)
    with caplog.at_level(logging.WARNING):
        li.ensure_fresh()

    record = li.resolve("TST_duplicate_loc")
    assert record is not None
    assert record["file"] == "localisation/english/b_l_english.yml"
    assert li.duplicates() == {
        ("l_english", "TST_duplicate_loc"): ["localisation/english/a_l_english.yml"]
    }
    assert not [r for r in caplog.records if "Duplicate key" in r.getMessage()]


def test_loc_index_rebuilds_stale_file(fake_mod_root, cache_dir):
    li = LocalisationIndex(fake_mod_root, cache_dir)
    assert li.resolve("TST_root") is not None

    loc_file = fake_mod_root / "localisation" / "english" / "test_l_english.yml"
    loc_file.write_text('l_english:\n TST_root: "Updated Root"\n', encoding="utf-8")
    li._stale_check.force_next()

    updated = li.resolve("TST_root")
    assert updated is not None
    assert updated["value"] == "Updated Root"


def test_loc_index_handles_legacy_version_suffix(fake_mod_root, cache_dir):
    li = LocalisationIndex(fake_mod_root, cache_dir)
    r = li.resolve("TST_versioned")
    assert r is not None
    assert r["value"] == "value with legacy version suffix"


@pytest.mark.parametrize(
    ("index_cls", "cache_name", "relpath", "expected_key"),
    [
        (
            ScriptedEffectIndex,
            "scripted_effect",
            "common/scripted_effects/test_effects.txt",
            "TST_test_effect",
        ),
        (
            ScriptedTriggerIndex,
            "scripted_trigger",
            "common/scripted_triggers/test_triggers.txt",
            "TST_test_trigger",
        ),
    ],
)
def test_scripted_index_version_bump_rebuilds_cached_parse_errors(
    fake_mod_root, cache_dir, index_cls, cache_name, relpath, expected_key
):
    """Issue #300 follow-up: the scripted indexes bumped cache_version 2 -> 3 with the
    parser widening. A v2 cache holding a recorded parse error must be ignored
    wholesale and rebuilt from disk (persisted errors are trusted at version, so a
    bump is the invalidation)."""
    f = fake_mod_root / relpath
    sig = file_signature(f)
    assert sig is not None
    old = IndexCache(cache_dir, cache_name, 2)
    old.save_manifest({relpath: sig})
    old.save_data({"files": {relpath: []}, "parse_errors": {relpath: "parse failed: stale v2"}})

    index = index_cls(fake_mod_root, cache_dir)
    index.ensure_fresh()

    assert index.list_keys() == [expected_key]
    assert index.parse_errors() == []
    assert (index._cache.data_path).exists()


def test_idea_index_version_bump_rebuilds_misclassified_block_only_ideas(fake_mod_root, cache_dir):
    """A stale pre-fix idea cache holding the misclassified idea is rebuilt from disk."""
    relpath = "common/ideas/blocked_ideas.txt"
    f = fake_mod_root / relpath
    f.write_text(
        "ideas = {\n"
        "\thidden_ideas = {\n"
        "\t\tTST_monitor = { allowed_civil_war = { always = yes } }\n"
        "\t}\n"
        "}\n",
        encoding="utf-8",
    )
    sig = file_signature(f)
    assert sig is not None
    # Seed a v3 cache exactly as the pre-fix extractor would have written it.
    old = IndexCache(cache_dir, "idea", 3)
    old.save_manifest({relpath: sig})
    old.save_data(
        {
            "files": {
                relpath: [
                    {
                        "id": "allowed_civil_war",
                        "category": "hidden_ideas",
                        "slot": "TST_monitor",
                        "line": None,
                    }
                ]
            },
            "parse_errors": {},
        }
    )

    index = IdeaIndex(fake_mod_root, cache_dir, include_vanilla=False)
    index.ensure_fresh()

    assert index.resolve("TST_monitor") is not None
    assert "allowed_civil_war" not in index.list_keys()
    assert (index._cache.data_path).exists()


def test_loc_index_parallel_build(fake_mod_root, cache_dir, monkeypatch):
    monkeypatch.delenv("MD_MCP_SERIAL_PARSE", raising=False)
    loc_dir = fake_mod_root / "localisation" / "english"
    for number in range(4):
        (loc_dir / f"parallel_{number}_l_english.yml").write_text(
            f'l_english:\n TST_parallel_{number}: "Parallel {number}"\n', encoding="utf-8"
        )

    li = LocalisationIndex(fake_mod_root, cache_dir)
    li.ensure_fresh()

    rec = li.resolve("TST_parallel_3")
    assert rec is not None
    assert rec["value"] == "Parallel 3"


def test_loc_index_fallback_to_english(fake_mod_root, cache_dir):
    li = LocalisationIndex(fake_mod_root, cache_dir)
    # No German fixture — should fall back to English.
    r = li.resolve("TST_root", lang="de")
    assert r is not None
    assert r["value"] == "The Root Focus"
    assert r["lang"] == "en"


def test_generic_index_duplicates_empty_by_default(fake_mod_root, cache_dir):
    idx = IdeaIndex(fake_mod_root, cache_dir, include_vanilla=False)
    idx.ensure_fresh()
    assert idx.duplicates() == {}


def test_generic_index_logs_duplicate_key(tmp_path, cache_dir, caplog):
    root = tmp_path / "DupMod"
    ideas_dir = root / "common" / "ideas"
    ideas_dir.mkdir(parents=True)
    (ideas_dir / "a_ideas.txt").write_text(_DUP_IDEA, encoding="utf-8")
    (ideas_dir / "b_ideas.txt").write_text(_DUP_IDEA, encoding="utf-8")

    idx = IdeaIndex(root, cache_dir, include_vanilla=False)
    with caplog.at_level(logging.WARNING):
        idx.ensure_fresh()

    rec = idx.resolve("TST_dup")
    assert rec is not None
    files = {"common/ideas/a_ideas.txt", "common/ideas/b_ideas.txt"}
    winner = rec["file"]
    shadowed = next(iter(files - {winner}))

    assert idx.duplicates() == {"TST_dup": [shadowed]}

    dup_warnings = [r for r in caplog.records if "TST_dup" in r.getMessage()]
    assert len(dup_warnings) == 1
    assert shadowed in dup_warnings[0].getMessage()
    assert winner in dup_warnings[0].getMessage()


def test_generic_index_three_way_duplicate_last_write_wins(tmp_path, cache_dir, caplog):
    root = tmp_path / "DupMod3"
    ideas_dir = root / "common" / "ideas"
    ideas_dir.mkdir(parents=True)
    (ideas_dir / "a_ideas.txt").write_text(_DUP_IDEA_3WAY, encoding="utf-8")
    (ideas_dir / "b_ideas.txt").write_text(_DUP_IDEA_3WAY, encoding="utf-8")
    (ideas_dir / "c_ideas.txt").write_text(_DUP_IDEA_3WAY, encoding="utf-8")

    idx = IdeaIndex(root, cache_dir, include_vanilla=False)
    with caplog.at_level(logging.WARNING):
        idx.ensure_fresh()

    # Canonical relpath order makes c_ideas.txt win.
    rec = idx.resolve("TST_dup3")
    assert rec is not None
    assert rec["file"] == "common/ideas/c_ideas.txt"
    assert idx.duplicates() == {
        "TST_dup3": ["common/ideas/a_ideas.txt", "common/ideas/b_ideas.txt"]
    }

    dup_warnings = [r for r in caplog.records if "TST_dup3" in r.getMessage()]
    assert len(dup_warnings) == 1


def test_generic_index_duplicate_within_single_file(tmp_path, cache_dir, caplog):
    root = tmp_path / "DupModSameFile"
    ideas_dir = root / "common" / "ideas"
    ideas_dir.mkdir(parents=True)
    (ideas_dir / "a_ideas.txt").write_text(_DUP_IDEA_SAME_FILE, encoding="utf-8")

    idx = IdeaIndex(root, cache_dir, include_vanilla=False)
    with caplog.at_level(logging.WARNING):
        idx.ensure_fresh()

    rec = idx.resolve("TST_dup_same_file")
    assert rec is not None
    assert rec["file"] == "common/ideas/a_ideas.txt"
    assert idx.duplicates() == {"TST_dup_same_file": ["common/ideas/a_ideas.txt"]}

    dup_warnings = [r for r in caplog.records if "TST_dup_same_file" in r.getMessage()]
    assert len(dup_warnings) == 1


def test_generic_index_duplicate_cleared_after_fix(tmp_path, cache_dir):
    root = tmp_path / "DupModFix"
    ideas_dir = root / "common" / "ideas"
    ideas_dir.mkdir(parents=True)
    a_file = ideas_dir / "a_ideas.txt"
    # pi-lens-ignore: python-path-traversal
    a_file.write_text(_DUP_IDEA, encoding="utf-8")
    (ideas_dir / "b_ideas.txt").write_text(_DUP_IDEA, encoding="utf-8")

    idx = IdeaIndex(root, cache_dir, include_vanilla=False)
    idx.ensure_fresh()
    assert "TST_dup" in idx.duplicates()

    # pi-lens-ignore: python-path-traversal
    a_file.write_text(
        "ideas = {\n\tcountry = {\n\t\tTST_no_longer_dup = { picture = generic_idea }\n\t}\n}\n",
        encoding="utf-8",
    )
    idx._stale_check.force_next()
    idx.ensure_fresh()

    assert "TST_dup" not in idx.duplicates()
    assert idx.resolve("TST_dup") is not None  # b_ideas.txt still defines it


def test_generic_index_duplicates_populated_on_cache_hit(tmp_path, cache_dir):
    root = tmp_path / "DupModCache"
    ideas_dir = root / "common" / "ideas"
    ideas_dir.mkdir(parents=True)
    (ideas_dir / "a_ideas.txt").write_text(_DUP_IDEA, encoding="utf-8")
    (ideas_dir / "b_ideas.txt").write_text(_DUP_IDEA, encoding="utf-8")

    idx1 = IdeaIndex(root, cache_dir, include_vanilla=False)
    idx1.ensure_fresh()
    assert "TST_dup" in idx1.duplicates()  # sanity: the fixture above does collide

    # A brand-new instance over the same cache dir loads from the persisted
    # cache (nothing stale, no reparse) rather than rebuilding from scratch.
    # Canonical relpath order makes b_ideas.txt win both times.
    idx2 = IdeaIndex(root, cache_dir, include_vanilla=False)
    dups2 = idx2.duplicates()
    assert "TST_dup" in dups2
    rec2 = idx2.resolve("TST_dup")
    assert rec2 is not None
    assert rec2["file"] == "common/ideas/b_ideas.txt"
    assert dups2["TST_dup"] == ["common/ideas/a_ideas.txt"]
    rec1 = idx1.resolve("TST_dup")
    assert rec1 is not None
    assert rec2["file"] == rec1["file"]  # cache hit matches cold build


def test_generic_index_duplicates_no_cross_key_interference(tmp_path, cache_dir, caplog):
    root = tmp_path / "DupModTwoKeys"
    ideas_dir = root / "common" / "ideas"
    ideas_dir.mkdir(parents=True)
    (ideas_dir / "a_ideas.txt").write_text(_DUP_TWO_KEYS, encoding="utf-8")
    (ideas_dir / "b_ideas.txt").write_text(_DUP_TWO_KEYS, encoding="utf-8")

    idx = IdeaIndex(root, cache_dir, include_vanilla=False)
    with caplog.at_level(logging.WARNING):
        idx.ensure_fresh()

    dups = idx.duplicates()
    assert set(dups.keys()) == {"TST_dup_x", "TST_dup_y"}
    assert len(dups["TST_dup_x"]) == 1
    assert len(dups["TST_dup_y"]) == 1

    x_warnings = [r for r in caplog.records if "TST_dup_x" in r.getMessage()]
    y_warnings = [r for r in caplog.records if "TST_dup_y" in r.getMessage()]
    assert len(x_warnings) == 1
    assert len(y_warnings) == 1


def test_duplicate_winner_is_deterministic_across_cold_builds_and_cache_hits(tmp_path):
    root = tmp_path / "DupModDet"
    ideas_dir = root / "common" / "ideas"
    ideas_dir.mkdir(parents=True)
    (ideas_dir / "a_ideas.txt").write_text(_DUP_IDEA, encoding="utf-8")
    (ideas_dir / "b_ideas.txt").write_text(_DUP_IDEA, encoding="utf-8")

    cache1 = tmp_path / "cache1"
    idx1 = IdeaIndex(root, cache1, include_vanilla=False)
    idx1.ensure_fresh()
    winner1 = idx1.resolve("TST_dup")
    assert winner1 is not None
    assert winner1["file"] == "common/ideas/b_ideas.txt"

    cache2 = tmp_path / "cache2"
    idx2 = IdeaIndex(root, cache2, include_vanilla=False)
    idx2.ensure_fresh()
    winner2 = idx2.resolve("TST_dup")
    assert winner2 is not None
    assert winner2["file"] == winner1["file"]

    idx3 = IdeaIndex(root, cache1, include_vanilla=False)
    winner3 = idx3.resolve("TST_dup")
    assert winner3 is not None
    assert winner3["file"] == winner1["file"]


@pytest.mark.integration
def test_focus_index_against_real_mod(real_mod_root, cache_dir):
    fi = FocusIndex(real_mod_root, cache_dir)
    fi.ensure_fresh()
    # Sanity floor — the mod should have at least 5000 focuses.
    assert len(fi.list_keys()) > 5000


@pytest.mark.integration
def test_loc_index_against_real_mod(real_mod_root, cache_dir):
    li = LocalisationIndex(real_mod_root, cache_dir)
    li.ensure_fresh()
    file = real_mod_root / script_file(real_mod_root, "localisation/english/0_energy_l_english.yml")
    keys = set(re.findall(r'^ ([\w.]+):\d* "', file.read_text(encoding="utf-8-sig"), re.M))
    assert keys and keys <= set(li.list_keys("en"))


@pytest.mark.integration
def test_idea_index_reads_block_only_lifecycle_ideas(real_mod_root, cache_dir):
    """Every idea file's records point at their definitions; temp cache."""
    idx = IdeaIndex(real_mod_root, cache_dir, include_vanilla=False)
    idx.ensure_fresh()

    from md_mcp.paradox import parse_string
    from md_mcp.paradox.nodes import node_line
    from md_mcp.paradox.schema import find_idea_nodes
    from md_mcp.util.encoding import read_text
    from md_mcp.util.line_numbers import line_starts

    lifecycle = {"allowed_civil_war", "on_add", "on_remove"}
    block_only = 0
    for relpath in idx.list_files():
        text = read_text(str(real_mod_root / relpath))
        root = parse_string(text)
        starts = line_starts(text)
        for rec in idx.records_for_file(relpath):
            nodes = find_idea_nodes(root, rec["id"])
            assert rec["line"] in [node_line(node, starts) for node in nodes], rec
            block_only += any(
                {child.name for child in node.children()} & lifecycle
                and all(isinstance(child.value, list) for child in node.children())
                for node in nodes
            )
    assert block_only

    # The lifecycle property names must not surface as idea IDs.
    keys = idx.list_keys()
    for prop in ("allowed_civil_war", "on_add", "on_remove"):
        assert prop not in keys


def test_manifest_missing_returns_none(tmp_path):
    cache = IndexCache(tmp_path, "focus", 2)
    assert cache.load_manifest() is None


def test_collect_files_dedupes_and_skips_predicate_rejects(tmp_path):
    submod = tmp_path / "Overlay"
    mod = tmp_path / "Mod"
    for root in (submod, mod):
        d = root / "common" / "decisions"
        d.mkdir(parents=True)
        (d / "shared.txt").write_text("shared", encoding="utf-8")
    (mod / "common" / "decisions" / "only_mod.txt").write_text("mod", encoding="utf-8")
    (mod / "common" / "decisions" / "drop_me.txt").write_text("drop", encoding="utf-8")

    got = collect_files(
        [submod, mod],
        "common/decisions",
        "*.txt",
        predicate=lambda p: p.name != "drop_me.txt",
    )
    names = [p.name for p in got]
    assert names == ["shared.txt", "only_mod.txt"]


def test_index_leaves_out_replaced_base_game_folders(tmp_path, cache_dir):
    mod, vanilla = tmp_path / "Mod", tmp_path / "Vanilla"
    for root, name in ((mod, "TST_mod"), (vanilla, "VAN_only")):
        (root / "common" / "ideas").mkdir(parents=True)
        (root / "common" / "ideas" / f"{name}.txt").write_text(
            f"ideas = {{ country = {{ {name} = {{ }} }} }}\n", encoding="utf-8"
        )
    descriptor = mod / "descriptor.mod"
    descriptor.write_text('replace_path = "common/ideas"\n', encoding="utf-8")
    index = IdeaIndex(mod, cache_dir, vanilla)
    assert index.list_keys() == ["TST_mod"]

    descriptor.write_text('name = "x"\n', encoding="utf-8")
    force_refresh(index)
    assert index.list_keys() == ["TST_mod", "VAN_only"]

    # The cached record of the base game file goes with it.
    descriptor.write_text('replace_path = "common/ideas"\n', encoding="utf-8")
    assert IdeaIndex(mod, cache_dir, vanilla).list_keys() == ["TST_mod"]


@pytest.mark.parametrize("langs", ["en", "de"], ids=["indexed", "scanned"])
def test_localisation_in_a_replace_folder_wins(tmp_path, cache_dir, langs):
    submod, mod, vanilla = (tmp_path / name for name in ("Sub", "Mod", "Vanilla"))
    write_loc(vanilla, "localisation/english/z_l_english.yml", "l_english", "K", "game")
    write_loc(mod, "localisation/english/y_l_english.yml", "l_english", "K", "mod")
    rel = "localisation/english/replace/a_l_english.yml"
    fixed = write_loc(submod, rel, "l_english", "K", "submod")
    index = LocalisationIndex(mod, cache_dir, vanilla, submod_root=submod, langs=langs)

    def value() -> object:
        force_refresh(index)
        for scan in index._scans.values():
            scan.stale_check.force_next()
        return (index.resolve("K", "en") or {}).get("value")

    assert value() == "submod"
    write_loc(mod, "localisation/english/y_l_english.yml", "l_english", "K", "mod, edited")
    assert value() == "submod"
    fixed.unlink()
    assert value() == "game"


def test_collect_files_records_absolute_path_for_out_of_root_subdir(tmp_path):
    outside = tmp_path / "Outside"
    outside.mkdir()
    (outside / "stray.txt").write_text("x", encoding="utf-8")

    got = collect_files([tmp_path / "Mod"], str(outside), "*.txt")

    # Path("mod" / "/abs") collapses to the absolute dir, so the walk leaves the
    # root; the ValueError fallback records the absolute path instead of raising.
    assert [str(p) for p in got] == [str(outside / "stray.txt")]


def test_signatures_skip_a_missing_file(tmp_path):
    mod = tmp_path / "Mod"
    mod.mkdir()
    present = mod / "a.txt"
    present.write_text("x", encoding="utf-8")

    assert file_signature(mod / "gone.txt") is None
    assert list(signatures_for([present, mod / "gone.txt"], mod)) == ["a.txt"]


def test_signatures_key_a_path_outside_every_root_by_the_path_itself(tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")

    assert list(signatures_for([outside], [tmp_path / "Mod"])) == [outside.as_posix()]


def test_resolve_root_returns_the_first_root_holding_the_file(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (second / "a.txt").write_text("x", encoding="utf-8")

    assert resolve_root([first, second], "a.txt") == second
    assert resolve_root([first, second], "missing.txt") is None


def _echo(abs_path: str, relpath: str, close_blocks_at_eof: bool = False) -> list[str]:
    return [abs_path, relpath]


def _explode(abs_path: str, relpath: str, close_blocks_at_eof: bool = False) -> list[str]:
    raise RuntimeError("boom")


def test_parser_dispatch_skips_an_unresolved_path_and_swallows_a_failing_parser():
    assert _parser_dispatch((_echo, "/abs/a.txt", "a.txt", False)) == ["/abs/a.txt", "a.txt"]
    assert _parser_dispatch((_echo, "", "a.txt", False)) is None
    assert _parser_dispatch((_explode, "/abs/a.txt", "a.txt", False)) is None


def _parse_with_a_keyless_record(
    abs_path: str, relpath: str, close_blocks_at_eof: bool = False
) -> list[dict]:
    return [{"note": "no id"}, {"id": "TST_keyed"}]


class _KeylessIndex(GenericTxtIndex):
    cache_name = "keyless"
    subdir = "common/first"
    parser_fn = staticmethod(_parse_with_a_keyless_record)


class _NoParserIndex(GenericTxtIndex):
    cache_name = "no-parser"
    subdir = "common/first"


def _one_file_mod(tmp_path: Path) -> Path:
    root = tmp_path / "Mod"
    (root / "common" / "first").mkdir(parents=True)
    (root / "common" / "first" / "a.txt").write_text("x", encoding="utf-8")
    return root


def test_record_without_the_primary_key_is_kept_out_of_the_key_map(tmp_path, cache_dir):
    index = _KeylessIndex(_one_file_mod(tmp_path), cache_dir, include_vanilla=False)

    assert index.list_keys() == ["TST_keyed"]


def test_rebuild_pauses_the_garbage_collector_and_restores_it(tmp_path, cache_dir, monkeypatch):
    collecting: list[bool] = []

    def parse(abs_path: str, relpath: str, close_blocks_at_eof: bool = False) -> list[dict]:
        collecting.append(gc.isenabled())
        return [{"id": relpath}]

    monkeypatch.setattr(_KeylessIndex, "parser_fn", staticmethod(parse))
    root = _one_file_mod(tmp_path)
    assert gc.isenabled()

    _KeylessIndex(root, cache_dir, include_vanilla=False).ensure_fresh()
    assert collecting == [False]
    assert gc.isenabled()

    with pytest.raises(NotImplementedError):
        _NoParserIndex(root, cache_dir, include_vanilla=False).ensure_fresh()
    assert gc.isenabled(), "a failed rebuild must turn collection back on"


def test_parse_files_routes_the_vanilla_root_flag_per_file(tmp_path):
    """`parser_fn` receives `close_blocks_at_eof=True` for files that live under the
    vanilla reference install (the parser_fn protocol, issue #300); mod-side files
    keep strict parsing, and duplicates resolve to the mod first."""
    mod = _one_file_mod(tmp_path)
    vanilla = tmp_path / "Vanilla"
    (vanilla / "common" / "first").mkdir(parents=True)
    (vanilla / "common" / "first" / "v.txt").write_text("x", encoding="utf-8")
    seen: dict[str, bool] = {}

    def capture(abs_path: str, relpath: str, close_blocks_at_eof: bool) -> list[dict]:
        seen[relpath] = close_blocks_at_eof
        return [{"id": relpath}]

    roots = [mod, vanilla]
    parsed = parse_files(
        capture,
        roots,
        [
            "common/first/a.txt",  # in both: resolves to mod (first root wins)
            "common/first/v.txt",  # vanilla only
            "common/first/gone.txt",  # nowhere
        ],
        missing=None,
        vanilla_root=vanilla,
    )

    assert seen == {"common/first/a.txt": False, "common/first/v.txt": True}
    assert parsed[0] == [{"id": "common/first/a.txt"}]
    assert parsed[1] == [{"id": "common/first/v.txt"}]
    assert parsed[2] is None


@pytest.mark.parametrize("serial", [True, False], ids=["serial", "pooled"])
def test_parse_files_gives_an_unresolved_file_the_missing_result(tmp_path, monkeypatch, serial):
    root = tmp_path / "Mod"
    (root / "common").mkdir(parents=True)
    present = [f"common/{name}.txt" for name in "abcd"]
    for relpath in present:
        (root / relpath).write_text("x", encoding="utf-8")
    if not serial:
        monkeypatch.delenv("MD_MCP_SERIAL_PARSE")

    parsed = parse_files(_echo, [root], [*present, "common/gone.txt"], missing="not found")

    assert parsed[:4] == [[str(root / relpath), relpath] for relpath in present]
    assert parsed[4] == "not found"


def test_index_without_a_parser_fn_says_so(tmp_path, cache_dir):
    index = _NoParserIndex(_one_file_mod(tmp_path), cache_dir, include_vanilla=False)

    with pytest.raises(NotImplementedError, match="parser_fn"):
        index.ensure_fresh()


def test_focus_index_persists_parse_errors(fake_mod_root, cache_dir):
    broken = fake_mod_root / "common" / "national_focus" / "broken.txt"
    broken.write_text("focus_tree = { focus = { id = TST_broken x = {{{", encoding="utf-8")

    index = FocusIndex(fake_mod_root, cache_dir)
    index.ensure_fresh()
    errors = index.parse_errors()

    assert errors[0]["file"] == "common/national_focus/broken.txt"
    assert errors[0]["error"].startswith("parse failed:")
    assert index.resolve("TST_broken") is None

    reloaded = FocusIndex(fake_mod_root, cache_dir)
    assert reloaded.parse_errors() == errors


def test_loc_index_skips_junk_lines_and_reads_the_language_from_the_file_name(
    fake_mod_root, cache_dir
):
    english = fake_mod_root / "localisation" / "english"
    (english / "junk_l_english.yml").write_text(
        'l_english:\n this line is not an entry\n TST_after_junk: "kept"\n', encoding="utf-8"
    )
    headless = english / "headless_l_english.yml"
    headless.write_text(' TST_headless: "named by file"\n', encoding="utf-8")

    li = LocalisationIndex(fake_mod_root, cache_dir)

    kept = li.resolve("TST_after_junk")
    named = li.resolve("TST_headless")
    assert kept is not None and kept["value"] == "kept"
    assert named is not None and named["value"] == "named by file"
    # With no header and no language in the name there is nothing to file the keys under.
    assert _parse_loc_worker(str(headless), "headless.yml") == []


@pytest.mark.parametrize("old_parser_generation", ["", "-parser326"])
def test_negated_variable_invalidates_persisted_parse_error(
    fake_mod_root, cache_dir, old_parser_generation
):
    relpath = "common/scripted_effects/test_effects.txt"
    path = fake_mod_root / relpath
    path.write_text("TST_negated = { amount = -[?ukr_btr60_amount] }", encoding="utf-8")
    sig = file_signature(path)
    assert sig is not None
    assert ScriptedEffectIndex.cache_version > 3
    payload = {"files": {}, "parse_errors": {relpath: "Invalid token"}}
    # Ignore the unversioned file at the current version and both historical names at v3.
    stale = IndexCache(cache_dir, "scripted_effect", ScriptedEffectIndex.cache_version)
    stale.save_manifest({relpath: sig})
    stale.save_data(payload)
    historical = IndexCache(cache_dir, "scripted_effect" + old_parser_generation, 3)
    historical.save_manifest({relpath: sig})
    historical.save_data(payload)
    index = ScriptedEffectIndex(fake_mod_root, cache_dir)
    index.ensure_fresh()
    assert index._cache.data_path != stale.data_path
    assert "TST_negated" in index.list_keys()
    assert index.parse_errors() == []
    assert stale.load_data() == payload
    assert historical.load_data() == payload


def test_meta_effect_parameter_rebuilds_previous_parser_generation(fake_mod_root, cache_dir):
    relpath = "common/scripted_effects/test_effects.txt"
    path = fake_mod_root / relpath
    path.write_text(
        "TST_meta = { meta_effect = { text = { add_political_power = -[PP] } PP = 1 } }\n"
        "TST_d'x = { add_political_power = 1 }",
        encoding="utf-8",
    )
    sig = file_signature(path)
    assert sig is not None
    payload = {"files": {}, "parse_errors": {relpath: "Invalid token"}}
    stale = IndexCache(cache_dir, "scripted_effect-parser326", ScriptedEffectIndex.cache_version)
    stale.save_manifest({relpath: sig})
    stale.save_data(payload)
    index = ScriptedEffectIndex(fake_mod_root, cache_dir)
    index.ensure_fresh()
    assert index._cache.data_path != stale.data_path
    assert {"TST_meta", "TST_d'x"} <= set(index.list_keys())
    assert index.parse_errors() == []


@pytest.mark.integration
def test_real_mod_negated_variable_effect_index(real_mod_root, cache_dir):
    path = real_mod_root / "common/scripted_effects/99_UKR_scripted_effects.txt"
    if not path.exists() or "-[?ukr_btr60_amount]" not in path.read_text(encoding="utf-8-sig"):
        pytest.skip("checkout does not contain the UKR expression")
    index = ScriptedEffectIndex(real_mod_root, cache_dir, include_vanilla=False)
    relpath = path.relative_to(real_mod_root).as_posix()
    assert index.records_for_file(relpath)
    assert not any(error["file"] == relpath for error in index.parse_errors())


@pytest.mark.parametrize("old_version", [3, 4])
def test_digit_symbol_rebuilds_pre_generation_cache(fake_mod_root, cache_dir, old_version):
    relpath = "common/scripted_triggers/test_triggers.txt"
    path = fake_mod_root / relpath
    path.write_text("10_percent_x = { always = yes }", encoding="utf-8")
    sig = file_signature(path)
    assert sig is not None
    # 3 is main; 4 is #343's proposed version. Both must be invalidated.
    old = IndexCache(cache_dir, "scripted_trigger", old_version)
    old.save_manifest({relpath: sig})
    old.save_data({"files": {relpath: [{"id": "_percent_x", "file": relpath}]}})
    index = ScriptedTriggerIndex(fake_mod_root, cache_dir)
    index.cache_version = old_version
    index._cache = IndexCache(
        cache_dir, "scripted_trigger" + index.parser_cache_generation, old_version
    )
    assert index.resolve("10_percent_x") is not None
    assert "_percent_x" not in index.list_keys()
    assert index._cache.data_path.exists()


@pytest.mark.integration
def test_real_mod_digit_leading_trigger_resolves(real_mod_root, cache_dir, caplog):
    relpath = "common/scripted_triggers/01_political_triggers.txt"
    path = real_mod_root / relpath
    if not path.exists() or "10_percent_government_popularity" not in path.read_text("utf-8-sig"):
        pytest.skip("checkout does not contain the trigger")
    index = ScriptedTriggerIndex(real_mod_root, cache_dir, include_vanilla=False)
    result = index.resolve("10_percent_government_popularity")
    assert result is not None and result["file"] == relpath
    assert not any("_percent_government_popularity" in record.message for record in caplog.records)
