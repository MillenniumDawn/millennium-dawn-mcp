"""show_definition: source text for any indexed definition, anchored and paged."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from md_mcp.content_registry import INDEX_CLASSES
from md_mcp.tools.definition_text import DEFINITION_KINDS, show_definition_tool
from md_mcp.util.response import BUDGET_BYTES
from tests.support.mod import make_mod_root, mod_settings

FILES = {
    "common/national_focus/tst.txt": (
        "focus_tree = {\n"
        "\tid = tst_focus\n"
        "\tfocus = {\n"
        "\t\tid = TST_first\n"
        "\t\tx = 1\n"
        "\t}\n"
        "\tfocus = { id = TST_inline x = 2 }\n"
        "}\n"
    ),
    "common/scripted_effects/tst_effects.txt": (
        "# leading comment stays out\n"
        "TST_effect = {\n"
        "\t# kept comment\n"
        "\tadd_stability = 0.1\n"
        "}\n"
        "TST_other_effect = { add_political_power = 1 }\n"
    ),
    "common/characters/TST.txt": (
        "characters = {\n\tTST_person = {\n\t\tname = TST_person\n"
        "\t\tadvisor = { slot = political_advisor }\n\t}\n}\n"
    ),
    "common/country_tags/tst_tags.txt": 'TST = "countries/Testland.txt"\n',
    "history/countries/TST - Testland.txt": (
        "capital = 1\n\n2000.1.1 = {\n\tset_stability = 0.5\n}\n"
    ),
}


@pytest.fixture
def mod(tmp_path: Path):
    root = make_mod_root(tmp_path / "mod")
    for rel, text in FILES.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    settings = mod_settings(root, tmp_path / "cache")
    indexes = {
        attribute: cls(root, settings.cache_dir, None)
        for attribute, cls in INDEX_CLASSES.items()
        if attribute in DEFINITION_KINDS.values()
    }
    return settings, indexes


def _show(mod, kind: str, ident: str, **kwargs) -> dict:
    settings, indexes = mod
    return show_definition_tool(kind, ident, settings, indexes, **kwargs)


def test_returns_a_multi_line_block_with_its_comments(mod):
    result = _show(mod, "scripted_effect", "TST_effect")

    assert result["ok"] is True
    assert result["file"] == "common/scripted_effects/tst_effects.txt"
    assert (result["line"], result["end_line"]) == (2, 5)
    assert result["txt"] == "TST_effect = {\n\t# kept comment\n\tadd_stability = 0.1\n}"
    assert result["txt_next_offset"] is None


def test_picks_the_focus_block_for_a_focus_id(mod):
    first = _show(mod, "focus", "TST_first")
    inline = _show(mod, "focus", "TST_inline")

    assert first["txt"] == "\tfocus = {\n\t\tid = TST_first\n\t\tx = 1\n\t}"
    assert inline["txt"] == "\tfocus = { id = TST_inline x = 2 }"
    assert (inline["line"], inline["end_line"]) == (7, 7)


def test_returns_a_nested_definition_and_a_scalar_one(mod):
    person = _show(mod, "character", "TST_person")
    tag = _show(mod, "country_tag", "TST")

    assert person["txt"].startswith("\tTST_person = {\n\t\tname = TST_person")
    assert person["end_line"] == 5
    assert tag["txt"] == 'TST = "countries/Testland.txt"'


def test_returns_the_whole_file_for_country_history(mod):
    result = _show(mod, "country_history", "TST")

    assert result["txt"] == FILES["history/countries/TST - Testland.txt"]
    assert (result["line"], result["end_line"]) == (1, 5)


def test_pages_long_definitions(mod, monkeypatch):
    settings, _ = mod
    path = settings.mod_root / "common/scripted_effects/tst_effects.txt"
    body = "".join(f"\tset_variable = {{ var_{n} = {n} }}\n" for n in range(6000))
    path.write_text(f"TST_effect = {{\n{body}}}\n", encoding="utf-8")

    pages, offset = [], 0
    while offset is not None:
        result = _show(mod, "scripted_effect", "TST_effect", offset=offset)
        assert len(json.dumps(result, ensure_ascii=False).encode("utf-8")) <= BUDGET_BYTES
        pages.append(result["txt"])
        offset = result["txt_next_offset"]

    assert len(pages) > 1
    assert "".join(pages) == f"TST_effect = {{\n{body}}}"


@pytest.mark.parametrize(
    ("kind", "ident", "error"),
    [
        ("bogus", "x", "Unknown kind 'bogus'"),
        ("loc", "x", "Unknown kind 'loc'"),
        ("scripted_effect", "TST_missing", "Not found"),
        ("oob", "TST - Testland", "Not found"),
    ],
)
def test_reports_unknown_kinds_and_missing_ids(mod, kind, ident, error):
    result = _show(mod, kind, ident)

    assert result["ok"] is False
    assert error in result["error"]


@pytest.mark.parametrize(
    ("kind", "ident", "line"),
    [
        ("scripted_effect", "TST_effect", 1),
        ("scripted_effect", "TST_effect", 6),
        ("scripted_effect", "TST_effect", 99),
        ("focus", "TST_first", 7),
    ],
    ids=["comment", "another effect", "past the end", "another focus"],
)
def test_a_stale_index_line_never_returns_other_text(mod, monkeypatch, kind, ident, line):
    _, indexes = mod
    index = indexes[DEFINITION_KINDS[kind]]
    record = index.resolve(ident)
    monkeypatch.setattr(index, "resolve", lambda _id: {**record, "line": line})

    result = _show(mod, kind, ident)

    assert result["ok"] is False and "txt" not in result
    assert "index may be stale" in result["error"]


def test_a_miss_names_the_files_the_index_could_not_read(mod):
    settings, _ = mod
    (settings.mod_root / "common/scripted_effects/broken.txt").write_text("TST_broken = {\n")

    result = _show(mod, "scripted_effect", "TST_broken")

    assert result["error"] == "Not found"
    assert result["index_errors"]["sample"][0]["file"] == "common/scripted_effects/broken.txt"


def test_rejects_a_non_integer_offset(mod):
    result = _show(mod, "scripted_effect", "TST_effect", offset="soon")

    assert result == {"ok": False, "error": "offset must be an integer, got 'soon'"}
