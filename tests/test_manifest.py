"""list_country_content tests."""

from __future__ import annotations

from functools import partial
from typing import cast

import pytest

from md_mcp.analysis import manifest
from md_mcp.analysis.manifest import (
    _loc_files,
    _scan_files,
    _tag_file_pattern,
    list_country_content,
)
from md_mcp.indexes import (
    CharacterIndex,
    CountryTagIndex,
    DecisionIndex,
    EventIndex,
    FocusIndex,
    IdeaIndex,
    LocalisationIndex,
    MioIndex,
    ScriptedEffectIndex,
    ScriptedTriggerIndex,
    TraitIndex,
)
from md_mcp.indexes.event import _parse_event_file
from md_mcp.util.response import BUDGET_BYTES, enforce_budget, mcp_result_size
from tests.support.indexes import write_loc
from tests.support.mod import make_mod_root


def _build_indexes(fake_mod_root, cache_dir):
    return {
        "focus_index": FocusIndex(fake_mod_root, cache_dir),
        "event_index": EventIndex(fake_mod_root, cache_dir, include_vanilla=False),
        "decision_index": DecisionIndex(fake_mod_root, cache_dir, include_vanilla=False),
        "idea_index": IdeaIndex(fake_mod_root, cache_dir, include_vanilla=False),
        "loc_index": LocalisationIndex(fake_mod_root, cache_dir),
    }


def test_manifest_default_returns_counts_only(fake_mod_root, cache_dir):
    """No include= argument → counts + tiny samples, no full lists."""
    result = list_country_content(
        "TST", fake_mod_root, indexes=_build_indexes(fake_mod_root, cache_dir)
    )
    assert result["ok"]
    assert result["tag"] == "TST"
    assert "counts" in result
    assert result["counts"]["focuses"] >= 1
    # Default mode omits the heavy arrays entirely; samples may be present.
    assert "focuses" not in result
    assert "decisions" not in result


def test_manifest_include_specific_categories(fake_mod_root, cache_dir):
    """`include=[focuses, decisions]` returns those categories in full, counts for others."""
    result = list_country_content(
        "TST",
        fake_mod_root,
        include=["focuses", "decisions", "ideas"],
        indexes=_build_indexes(fake_mod_root, cache_dir),
    )
    assert result["tag"] == "TST"
    assert "TST_root" in result["focuses"]
    assert "TST_simple_decision" in result["decisions"]
    assert "TST_simple_idea" in result["ideas"]
    # event_files not requested.
    assert "event_files" not in result


def test_manifest_include_wildcard(fake_mod_root, cache_dir):
    """`include=['*']` returns every category."""
    result = list_country_content(
        "TST",
        fake_mod_root,
        include=["*"],
        indexes=_build_indexes(fake_mod_root, cache_dir),
    )
    assert "focuses" in result
    assert "decisions" in result
    assert "ideas" in result
    assert "loc_files" in result


def test_manifest_rejects_unknown_include_categories(fake_mod_root, cache_dir):
    result = list_country_content(
        "TST",
        fake_mod_root,
        include=["focuses", "focus"],
        indexes=_build_indexes(fake_mod_root, cache_dir),
    )
    assert result["ok"] is False
    assert "['focus']" in result["error"]
    assert "focuses" in result["error"]


def test_manifest_bounds_unknown_include_error(fake_mod_root):
    result = list_country_content(
        "TST", fake_mod_root, indexes={}, include=["*", "x" * BUDGET_BYTES]
    )
    assert result["ok"] is False
    assert mcp_result_size(result) <= BUDGET_BYTES
    assert "focuses" in result["error"]


def test_manifest_limit_per_category(fake_mod_root, cache_dir):
    """`limit_per_category` caps each returned list."""
    result = list_country_content(
        "TST",
        fake_mod_root,
        include=["focuses"],
        limit_per_category=1,
        indexes=_build_indexes(fake_mod_root, cache_dir),
    )
    assert len(result["focuses"]) == 1
    assert result.get("focuses_truncated") is True


def test_manifest_cuts_every_category_when_the_lists_are_too_big(
    fake_mod_root, cache_dir, monkeypatch
):
    indexes = _build_indexes(fake_mod_root, cache_dir)
    full = list_country_content("TST", fake_mod_root, include=["*"], indexes=indexes)
    assert not any(full[f"{name}_truncated"] for name in full["counts"])
    monkeypatch.setattr(
        manifest, "enforce_budget", partial(enforce_budget, budget=mcp_result_size(full) - 1)
    )

    cut = list_country_content("TST", fake_mod_root, include=["*"], indexes=indexes)

    longest = max(len(cut[name]) for name in cut["counts"])
    assert 0 < longest < max(cut["counts"].values())
    for name, count in cut["counts"].items():
        assert cut[name] == full[name][:longest]
        assert cut[f"{name}_truncated"] is (count > longest)
    assert cut["size_truncated"] is True


def test_scan_files_walks_submod_then_mod_with_dedupe(tmp_path):
    submod = tmp_path / "Overlay"
    mod = tmp_path / "Mod"
    for root in (submod, mod):
        d = root / "history" / "countries"
        d.mkdir(parents=True)
        (d / "TST_shared.txt").write_text("shared", encoding="utf-8")
    countries = mod / "history" / "countries"
    (countries / "TST_extra.txt").write_text("extra", encoding="utf-8")
    (countries / "history_TST.txt").write_text("suffix match", encoding="utf-8")
    (countries / "unrelated.txt").write_text("no match", encoding="utf-8")
    (countries / "TST_empty.txt").mkdir()  # rglob yields dirs; only files count

    out = _scan_files(mod, "history/countries", prefix="TST", submod_root=submod)

    assert out == [
        "history/countries/TST_extra.txt",
        "history/countries/TST_shared.txt",
        "history/countries/history_TST.txt",
    ]

    (submod / "descriptor.mod").write_text(
        'replace_path = "history/countries/"\n', encoding="utf-8"
    )
    assert _scan_files(mod, "history/countries", prefix="TST", submod_root=submod) == [
        "history/countries/TST_shared.txt"
    ]


def test_scan_files_skips_missing_roots(tmp_path):
    mod = tmp_path / "Mod"
    out = _scan_files(mod, "history/countries", prefix="TST")
    assert out == []


def test_manifest_uses_explicit_country_file_mapping_for_long_names(fake_mod_root, cache_dir):
    history = fake_mod_root / "history" / "countries"
    history.parent.mkdir(parents=True, exist_ok=True)
    history.mkdir(parents=True, exist_ok=True)
    (history / "TST - Testland.txt").write_text("capital = 1\n", encoding="utf-8")
    (history / "TST - Testland 2.txt").write_text("capital = 2\n", encoding="utf-8")
    (history / "TSTISH - Testland.txt").write_text("capital = 3\n", encoding="utf-8")
    event = fake_mod_root / "events" / "Testland.txt"
    event.write_text(
        "add_namespace = Testland\ncountry_event = { id = Testland.1 }\n",
        encoding="utf-8",
    )
    shared_event = fake_mod_root / "events" / "shared_events.txt"
    shared_event.write_text(
        "add_namespace = Common\ncountry_event = { id = Common.1\n\ttrigger = { tag = TST }\n}\n",
        encoding="utf-8",
    )

    class CacheFreeEvents:
        def __init__(self, records):
            self.records = {item["id"]: item for item in records}

        def ensure_fresh(self):
            pass

        def list_keys(self):
            return list(self.records)

        def resolve(self, key):
            return self.records.get(key)

    parsed_events = [
        {**item, "file": "events/Testland.txt"}
        for item in (_parse_event_file(str(event), "events/Testland.txt").records or [])
    ]
    parsed_events.extend(
        {**item, "file": "events/shared_events.txt"}
        for item in (_parse_event_file(str(shared_event), "events/shared_events.txt").records or [])
    )
    event_adapter = CacheFreeEvents(parsed_events)
    tags = CountryTagIndex(fake_mod_root, cache_dir, include_vanilla=False)

    result = list_country_content(
        "TST",
        fake_mod_root,
        indexes={"country_tag_index": tags, "event_index": cast(EventIndex, event_adapter)},
        include=["events", "event_files", "history_files"],
    )

    assert result["event_files"] == ["events/Testland.txt"]
    assert result["history_files"] == [
        "history/countries/TST - Testland 2.txt",
        "history/countries/TST - Testland.txt",
    ]
    assert result["events"] == ["Testland.1"]
    assert "Common.1" not in result["events"]
    assert result["counts"]["history_files"] == len(result["history_files"])
    assert result["counts"]["event_files"] == len(result["event_files"])


def test_history_tag_separator_is_independent_of_country_long_name(fake_mod_root, cache_dir):
    tags_file = fake_mod_root / "common" / "country_tags" / "test_tags.txt"
    tags_file.write_text(
        'TST = "countries/Testland.txt"\nPER = "countries/Persia.txt"\n',
        encoding="utf-8",
    )
    history = fake_mod_root / "history" / "countries"
    history.mkdir(parents=True, exist_ok=True)
    for name in ("PER - Iran.txt", "PER - Iran 2.txt", "PERF - Iran.txt"):
        (history / name).write_text("capital = 1\n", encoding="utf-8")

    result = list_country_content(
        "PER",
        fake_mod_root,
        indexes={
            "country_tag_index": CountryTagIndex(fake_mod_root, cache_dir, include_vanilla=False)
        },
        include=["history_files"],
    )

    assert result["history_files"] == [
        "history/countries/PER - Iran 2.txt",
        "history/countries/PER - Iran.txt",
    ]
    assert result["counts"]["history_files"] == 2


def test_manifest_includes_definition_categories(fake_mod_root, cache_dir):
    result = list_country_content(
        "TST",
        fake_mod_root,
        indexes={
            "country_tag_index": CountryTagIndex(fake_mod_root, cache_dir, include_vanilla=False),
            "character_index": CharacterIndex(fake_mod_root, cache_dir, include_vanilla=False),
            "trait_index": TraitIndex(fake_mod_root, cache_dir, include_vanilla=False),
            "scripted_effect_index": ScriptedEffectIndex(
                fake_mod_root, cache_dir, include_vanilla=False
            ),
            "scripted_trigger_index": ScriptedTriggerIndex(
                fake_mod_root, cache_dir, include_vanilla=False
            ),
        },
        include=["country_tags", "characters", "character_files", "traits"],
    )
    assert result["country_tags"] == ["TST"]
    assert result["characters"] == ["TST_test_character"]
    assert result["character_files"] == ["common/characters/TST.txt"]
    assert result["traits"] == ["TST_test_trait"]


def test_manifest_counts_scanned_and_indexed_mio_file_once(fake_mod_root, cache_dir):
    rel = "common/military_industrial_organization/organizations/MD_TST_organizations.txt"
    path = fake_mod_root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("local_org = { }\n", encoding="utf-8")

    result = list_country_content(
        "TST",
        fake_mod_root,
        indexes={"mio_index": MioIndex(fake_mod_root, cache_dir)},
        include=["mios", "mio_files"],
    )

    assert result["mios"] == ["local_org"]
    assert result["mio_files"] == [rel]
    assert result["counts"]["mio_files"] == 1


def test_manifest_loc_files_cover_every_language(tmp_path):
    root = make_mod_root(tmp_path / "Mod")
    write_loc(root, "localisation/english/MD_focus_USA_l_english.yml", "l_english", "K", "v")
    write_loc(root, "localisation/german/MD_focus_USA_l_german.yml", "l_german", "K", "v")
    write_loc(root, "localisation/korean/MD_focus_USA_l_korean.yml", "l_korean", "K", "v")
    write_loc(root, "localisation/english/MD_focus_ISR_l_english.yml", "l_english", "K", "v")
    # No language suffix: HOI4 never loads it, so the manifest must not list it.
    write_loc(root, "localisation/english/MD_focus_USA_I_english.yml", "l_english", "K", "v")
    index = LocalisationIndex(root, tmp_path / "cache", None, langs=("en",))

    result = list_country_content("USA", root, indexes={"loc_index": index}, include=["loc_files"])

    assert result["loc_files"] == [
        "localisation/english/MD_focus_USA_l_english.yml",
        "localisation/german/MD_focus_USA_l_german.yml",
        "localisation/korean/MD_focus_USA_l_korean.yml",
    ]
    assert _loc_files(None, "USA") == []


def test_manifest_loc_files_include_vanilla_root(tmp_path):
    root = make_mod_root(tmp_path / "Mod")
    vanilla = tmp_path / "hoi4"
    write_loc(root, "localisation/english/MD_focus_USA_l_english.yml", "l_english", "K", "v")
    write_loc(vanilla, "localisation/english/USA_l_english.yml", "l_english", "K", "v")
    index = LocalisationIndex(root, tmp_path / "cache", vanilla, langs=("en",))

    assert _loc_files(index, "USA") == [
        "localisation/english/MD_focus_USA_l_english.yml",
        "localisation/english/USA_l_english.yml",
    ]

    (root / "descriptor.mod").write_text(
        'replace_path = "localisation/english"\n', encoding="utf-8"
    )
    assert _loc_files(index, "USA") == ["localisation/english/MD_focus_USA_l_english.yml"]


def test_manifest_loc_files_skip_a_root_without_localisation(tmp_path):
    root = make_mod_root(tmp_path / "Mod")
    vanilla = tmp_path / "hoi4"
    vanilla.mkdir()
    write_loc(root, "localisation/english/USA_l_english.yml", "l_english", "K", "v")
    index = LocalisationIndex(root, tmp_path / "cache", vanilla, langs=("en",))

    assert _loc_files(index, "USA") == ["localisation/english/USA_l_english.yml"]


def test_history_files_are_empty_for_a_tag_the_index_does_not_know(fake_mod_root, cache_dir):
    result = list_country_content(
        "ZZZ",
        fake_mod_root,
        indexes={
            "country_tag_index": CountryTagIndex(fake_mod_root, cache_dir, include_vanilla=False)
        },
        include=["history_files"],
    )

    assert result["history_files"] == []
    assert result["counts"]["history_files"] == 0


def test_tag_pattern_accepts_windows_separators():
    pattern = _tag_file_pattern("USA")
    assert pattern.search("localisation\\english\\USA_l_english.yml")
    assert pattern.search("localisation/english/MD_focus_USA_l_english.yml")
    assert pattern.search("localisation\\english\\MD_focus_USA_l_english.yml")
    assert not pattern.search("localisation/english/MD_focus_USAX_l_english.yml")
    assert not pattern.search("localisation/english/MUSA_l_english.yml")


@pytest.mark.parametrize(
    ("country", "event_file"),
    [
        ("Testland", "05_testland.txt"),
        ("Testland", "Testland_events.txt"),
        ("Testland", "05_testland_events.txt"),
        ("Testland", "testland.txt"),
        ("United Kingdom", "05_united_kingdom.txt"),
        ("05_Testland", "05_Testland.txt"),
    ],
)
def test_manifest_matches_numbered_and_suffixed_country_event_files(
    fake_mod_root, cache_dir, country, event_file
):
    tags_file = fake_mod_root / "common" / "country_tags" / "test_tags.txt"
    tags_file.write_text(f'TST = "countries/{country}.txt"\n', encoding="utf-8")
    path = fake_mod_root / "events" / event_file
    path.write_text("add_namespace = tl\ncountry_event = { id = tl.1 }\n", encoding="utf-8")
    events = EventIndex(fake_mod_root, cache_dir, include_vanilla=False)
    tags = CountryTagIndex(fake_mod_root, cache_dir, include_vanilla=False)

    result = list_country_content(
        "TST",
        fake_mod_root,
        indexes={"country_tag_index": tags, "event_index": events},
        include=["events", "event_files"],
    )

    assert f"events/{event_file}" in result["event_files"]
    assert "tl.1" in result["events"]


def test_manifest_does_not_match_a_longer_country_name(fake_mod_root, cache_dir):
    path = fake_mod_root / "events" / "05_testland_republic.txt"
    path.write_text("add_namespace = tr\ncountry_event = { id = tr.1 }\n", encoding="utf-8")
    events = EventIndex(fake_mod_root, cache_dir, include_vanilla=False)
    tags = CountryTagIndex(fake_mod_root, cache_dir, include_vanilla=False)

    result = list_country_content(
        "TST",
        fake_mod_root,
        indexes={"country_tag_index": tags, "event_index": events},
        include=["events"],
    )

    assert "tr.1" not in result["events"]
