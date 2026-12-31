"""find_references analysis tests."""

from __future__ import annotations

from functools import partial
from pathlib import Path

import pytest

from md_mcp.analysis import refs as refs_module
from md_mcp.analysis.refs import find_references
from md_mcp.content_registry import REFERENCE_PATTERNS
from md_mcp.paradox.schema import EVENT_KINDS
from md_mcp.util.response import enforce_budget, fit_prefix, mcp_result_size

_character_pattern = REFERENCE_PATTERNS["character"]
_country_tag_pattern = REFERENCE_PATTERNS["country_tag"]
_decision_pattern = REFERENCE_PATTERNS["decision"]
_event_pattern = REFERENCE_PATTERNS["event"]
_flag_pattern = REFERENCE_PATTERNS["flag"]
_focus_pattern = REFERENCE_PATTERNS["focus"]
_idea_pattern = REFERENCE_PATTERNS["idea"]
_loc_pattern = REFERENCE_PATTERNS["loc"]
_named_definition_pattern = REFERENCE_PATTERNS["scripted_effect"]
_sprite_pattern = REFERENCE_PATTERNS["sprite"]
_trait_pattern = REFERENCE_PATTERNS["trait"]
_variable_pattern = REFERENCE_PATTERNS["variable"]


def test_event_pattern_matches_every_canonical_event_kind():
    assert any(EVENT_KINDS)
    pattern = _event_pattern("TST.1")
    for kind in EVENT_KINDS:
        assert pattern.search(f"{kind} = TST.1") is not None
        assert pattern.search(f"{kind} = {{ id = TST.1 title = title }}") is not None
        assert pattern.search(f"my_{kind} = TST.1") is None
        assert pattern.search(f"{kind}_extra = TST.1") is None
        assert pattern.search(f"{kind} = TST.12") is None
        assert pattern.search(f"{kind} = {{ id = TST.12 }}") is None


def test_variable_pattern_matches_explicit_short_and_scoped_references():
    pattern = _variable_pattern("temp_opinion")
    assert pattern.search("set_temp_variable = { temp_opinion = 10 }") is not None
    assert pattern.search("check_variable = { var = ROOT.temp_opinion }") is not None
    assert pattern.search("check_variable = { var = ROOT.temp_opinion_extra }") is None
    assert pattern.search('check_variable = { var = "ROOT.temp_opinion" }') is not None
    assert pattern.search("has_variable = THIS.temp_opinion") is not None
    scoped_pattern = _variable_pattern("ROOT.temp_opinion")
    assert scoped_pattern.search("check_variable = { var = ROOT.temp_opinion }") is not None
    assert scoped_pattern.search('check_variable = { var = "ROOT.temp_opinion" }') is not None
    assert scoped_pattern.search('check_variable = { var = "THIS.temp_opinion" }') is None
    assert pattern.search("var = temp_opinion_extra") is None


@pytest.mark.parametrize(
    "reference",
    [
        "recruit_character = TST_person",
        "retire_character = TST_person",
        "promote_character = TST_person",
        "promote_character = { character = TST_person ideology = liberalism }",
        "is_character = TST_person",
    ],
)
def test_character_pattern_matches_recruit_retire_promote_and_is(reference):
    assert _character_pattern("TST_person").search(reference)


@pytest.mark.parametrize(
    "reference",
    [
        "add_country_leader_trait = TST_trait",
        "remove_country_leader_trait = TST_trait",
        "has_country_leader_with_trait = TST_trait",
        "add_unit_leader_trait = TST_trait",
        "remove_unit_leader_trait = TST_trait",
        "traits = { TST_other TST_trait }",
        "traits = {\n\tTST_other\n\tTST_trait\n}",
    ],
)
def test_trait_pattern_matches_leader_trait_effects_and_trait_lists(reference):
    assert _trait_pattern("TST_trait").search(reference)


def test_trait_pattern_ignores_other_blocks_and_longer_names():
    pattern = _trait_pattern("TST_trait")
    assert pattern.search("portraits = { TST_trait }") is None
    assert pattern.search("traits = { TST_trait_two }") is None
    assert pattern.search("traits = { } other = { TST_trait }") is None
    assert pattern.search("traits = { TST_trait = { } }") is None


@pytest.mark.parametrize(
    "reference",
    [
        "swap_ideas = { remove_idea = TST_old add_idea = TST_idea }",
        "swap_ideas = { remove_idea = TST_idea add_idea = TST_new }",
    ],
)
def test_idea_pattern_matches_both_sides_of_swap_ideas(reference):
    assert _idea_pattern("TST_idea").search(reference)


@pytest.mark.parametrize("keyword", ["add_ideas", "remove_ideas"])
def test_idea_pattern_matches_entries_of_idea_lists(keyword):
    pattern = _idea_pattern("TST_idea")
    assert pattern.search(f"{keyword} = {{ TST_other TST_idea }}")
    assert pattern.search(f"{keyword} = {{\n\t# note\n\tTST_other\n\tTST_idea\n}}")
    assert pattern.search(f"{keyword} = {{ TST_idea_two }}") is None
    assert pattern.search(f"{keyword} = {{ TST_other }} x = {{ TST_idea }}") is None


def test_focus_pattern_matches_completion_checks():
    assert _focus_pattern("TST_root").search("has_completed_focus = TST_root")
    assert _focus_pattern("TST_root").search("has_completed_focus = TST_root_two") is None


@pytest.mark.parametrize(
    ("kind", "directory", "script"),
    [
        ("trait", "common/decisions", "has_country_leader_with_trait = TST_target"),
        ("trait", "common/ideas", "manufacturer = { traits = { TST_target } }"),
        ("trait", "history/countries", "traits = {\n# TST_target\nTST_target\n}"),
        ("character", "common/on_actions", "retire_character = TST_target"),
        ("idea", "common/scripted_guis", "swap_ideas = {\nadd_idea = TST_target\n}"),
        ("idea", "common/on_actions", "swap_ideas = {\nremove_idea = TST_target\n}"),
    ],
)
def test_reference_sites_point_to_active_ids(fake_mod_root, kind, directory, script):
    path = fake_mod_root / directory / "new.txt"
    path.write_text(script, encoding="utf-8")

    result = find_references(fake_mod_root, kind, "TST_target")

    (site,) = result["matches"]
    assert site["line"] == script[: script.rindex("TST_target")].count("\n") + 1
    assert "TST_target" in site["snippet"]


def test_focus_and_idea_patterns_require_complete_dotted_identifiers():
    assert _focus_pattern("TST.root").search("focus = TST.root.extra") is None
    assert _focus_pattern("TST.root").search("focus = TST.root") is not None
    assert _idea_pattern("TST.idea").search("has_idea = TST.idea.extra") is None
    assert _idea_pattern("TST.idea").search("has_idea = TST.idea") is not None


@pytest.mark.parametrize(
    ("pattern_factory", "reference"),
    [
        (_decision_pattern, "decision = TST.id.extra"),
        (_flag_pattern, "has_country_flag = TST.id.extra"),
        (_country_tag_pattern, "country_event = TST.id.1"),
        (_character_pattern, "character = TST.id.extra"),
        (_trait_pattern, "add_trait = TST.id.extra"),
        (_loc_pattern, "TST.id.extra"),
        (_sprite_pattern, "GFX_TST.id.extra"),
        (_named_definition_pattern, "TST.id.extra = {}"),
    ],
)
def test_reference_patterns_require_complete_dotted_identifiers(pattern_factory, reference):
    target = "GFX_TST.id" if pattern_factory is _sprite_pattern else "TST.id"
    pattern = pattern_factory(target)
    assert pattern.search(reference) is None


def test_event_pattern_requires_complete_dotted_identifier():
    pattern = _event_pattern("TST.1")
    assert pattern.search("country_event = TST.1.extra") is None
    assert pattern.search("country_event = TST.1") is not None


def test_find_variable_references_ignores_comments_and_quoted_prose(fake_mod_root):
    path = fake_mod_root / "common" / "scripted_effects" / "variable_refs.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# set_temp_variable = { temp_opinion = 10 }\n"
        'custom_tooltip = "set_temp_variable = { temp_opinion = 10 }"\n'
        'custom_tooltip = "prose with an escaped \\" quote\\n'
        'set_temp_variable = { temp_opinion = 10 }\nstill quoted prose"\n'
        "set_temp_variable = {\n    temp_opinion = 10\n}\n"
        'var = "temp_opinion"\n',
        encoding="utf-8",
    )

    result = find_references(fake_mod_root, "variable", "temp_opinion")

    assert result["total"] == 2
    assert [match["line"] for match in result["matches"]] == [6, 8]
    assert [match["col"] for match in result["matches"]] == [5, 1]
    assert find_references(fake_mod_root, "variable", "temp_opinion", limit=1, offset=1)[
        "matches"
    ] == [result["matches"][1]]


@pytest.mark.parametrize(
    ("kind", "target", "text", "expected"),
    [
        ("event", "TST_block.1", "country_event = {\n\t# fires later\n\tid = TST_block.1\n}\n", 1),
        ("event", "TST_block.1", "country_event = {\n\t# id = TST_block.1\n}\n", 0),
        ("idea", "TST_block_idea", "add_ideas = {\n\t# comment\n\tidea = TST_block_idea\n}\n", 1),
        ("variable", "block_var", "set_temp_variable = {\n\t# note\n\tblock_var = 10\n}\n", 1),
        (
            "variable",
            "block_var",
            'check_variable = {\n\ttooltip = "x"\n\tvar = block_var value = 1\n}\n',
            1,
        ),
    ],
    ids=[
        "event-comment",
        "event-commented-target",
        "idea-comment",
        "variable-comment",
        "variable-string",
    ],
)
def test_find_references_judges_the_target_not_tokens_before_it(
    fake_mod_root, kind, target, text, expected
):
    path = fake_mod_root / "events" / "block_refs.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")

    assert find_references(fake_mod_root, kind, target)["total"] == expected


def test_swap_idea_matches_are_not_consumed_by_comments_or_each_other(fake_mod_root):
    path = fake_mod_root / "events" / "swap.txt"
    path.write_text(
        "swap_ideas = {\n"
        "  remove_idea = TST_reset\n"
        "  add_idea = TST_reset\n"
        "  # add_idea = TST_reset\n"
        "}\n"
    )
    hits = find_references(fake_mod_root, "idea", "TST_reset")
    assert [m["line"] for m in hits["matches"]] == [2, 3]


def test_find_variable_references_match_quoted_scoped_values_only_in_code(fake_mod_root):
    path = fake_mod_root / "common" / "scripted_effects" / "quoted_scoped_refs.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '# check_variable = { var = "ROOT.temp_opinion" }\n'
        'custom_tooltip = "check_variable = { var = \\"ROOT.temp_opinion\\" }"\n'
        'check_variable = { var = "ROOT.temp_opinion" }\n'
        'check_variable = { var = "THIS.temp_opinion" }\n'
        'check_variable = { var = "ROOT.temp_opinion_extra" }\n',
        encoding="utf-8",
    )

    base_matches = find_references(fake_mod_root, "variable", "temp_opinion")
    root_matches = find_references(fake_mod_root, "variable", "ROOT.temp_opinion")
    this_matches = find_references(fake_mod_root, "variable", "THIS.temp_opinion")

    assert base_matches["total"] == 2
    assert root_matches["total"] == 1
    assert this_matches["total"] == 1
    assert [match["line"] for match in root_matches["matches"]] == [3]


def test_loc_references_keep_marked_localisation_text_but_ignore_comments_and_prose(fake_mod_root):
    loc_path = fake_mod_root / "localisation" / "english" / "loc_l_english.yml"
    loc_path.parent.mkdir(parents=True, exist_ok=True)
    target = "TST_loc_marker_unique"
    loc_path.write_text(
        f'FOO:0 "text ${target}$, plain mention {target}, marker [{target}]" # {target}\n'
        f'BAR:0 "quoted prose mentioning {target} without a reference marker"\n',
        encoding="utf-8",
    )
    script_path = fake_mod_root / "common" / "scripted_effects" / "loc_refs.txt"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        f'# custom_effect_tooltip = "{target}"\n'
        f'custom_effect_tooltip = "{target}"\n'
        f'custom_effect_tooltip = "quoted prose mentioning {target}"\n',
        encoding="utf-8",
    )

    result = find_references(fake_mod_root, "loc", target)

    assert result["total"] == 3
    assert {match["file"] for match in result["matches"]} == {
        "localisation/english/loc_l_english.yml",
        "common/scripted_effects/loc_refs.txt",
    }
    assert [match["line"] for match in result["matches"]] == [1, 1, 2]


def test_loc_value_with_inner_quotes_ends_at_its_line(fake_mod_root):
    """HOI4 reads a loc value from the first to the last quote on its line."""
    loc_path = fake_mod_root / "localisation" / "english" / "quotes_l_english.yml"
    loc_path.parent.mkdir(parents=True, exist_ok=True)
    loc_path.write_text(
        'l_english:\n FOO:0 "a 5" gun"\n TST_after_odd_quotes:0 "text"\n',
        encoding="utf-8",
    )

    result = find_references(fake_mod_root, "loc", "TST_after_odd_quotes")

    assert [match["line"] for match in result["matches"]] == [3]


def test_find_references_keeps_quoted_gui_sprite_values(fake_mod_root):
    path = fake_mod_root / "interface" / "sprites.gui"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '# spriteType = { name = "GFX_test_icon" }\n'
        'spriteType = { name = "GFX_test_icon" texturefile = "gfx/test.dds" }\n'
        'buttonType = { name = "other" }\n',
        encoding="utf-8",
    )

    result = find_references(fake_mod_root, "sprite", "GFX_test_icon")

    assert result["total"] == 1
    assert result["matches"][0]["line"] == 2
    assert result == find_references(fake_mod_root, "sprite", "GFX_test_icon", prefilter=False)


def test_find_focus_references_in_focus_file(fake_mod_root):
    # TST_branch_a has prerequisite = { focus = TST_root }, so 'focus = TST_root' appears
    r = find_references(fake_mod_root, "focus", "TST_root")
    assert r["ok"]
    assert r["total"] >= 2  # TST_branch_a and TST_branch_b both prereq TST_root
    files = {m["file"] for m in r["matches"]}
    assert "common/national_focus/test.txt" in files


def test_find_idea_references(fake_mod_root):
    # TST_root has `available = { has_idea = TST_starter }`
    r = find_references(fake_mod_root, "idea", "TST_starter")
    assert r["ok"]
    assert r["total"] >= 1
    assert any("has_idea" in m["snippet"] for m in r["matches"])


def test_find_loc_references_returns_definitions_and_uses(fake_mod_root):
    # TST_root is defined in the loc file and used as a focus id (which appears in the focus file).
    r = find_references(fake_mod_root, "loc", "TST_root")
    assert r["ok"]
    files = {m["file"] for m in r["matches"]}
    # Should find both the loc definition (.yml) and the focus id reference (.txt).
    assert any(f.endswith(".yml") for f in files)
    assert any(f.endswith(".txt") for f in files)


def test_find_references_unknown_kind(fake_mod_root):
    r = find_references(fake_mod_root, "bogus", "x")
    assert r["ok"] is False
    assert "kind" in r["error"]


def test_find_references_respects_limit(fake_mod_root):
    r = find_references(fake_mod_root, "focus", "TST_root", limit=1)
    assert r["returned"] == 1
    assert r["truncated"] is True
    assert r["total"] >= 2


@pytest.mark.parametrize(
    ("files_only", "list_key", "count_key", "total_key"),
    [(False, "matches", "returned", "total"), (True, "files", "files_returned", "total_files")],
)
def test_find_references_keeps_a_prefix_over_budget(
    fake_mod_root, monkeypatch, files_only, list_key, count_key, total_key
):
    budget = 700
    monkeypatch.setattr(refs_module, "fit_prefix", partial(fit_prefix, budget=budget))
    monkeypatch.setattr(refs_module, "enforce_budget", partial(enforce_budget, budget=budget))

    r = find_references(fake_mod_root, "loc", "TST_root", limit=1000, files_only=files_only)

    assert mcp_result_size(r) <= budget
    assert f"{list_key}_dropped" not in r
    assert r[count_key] == len(r[list_key]) > 0
    assert r[count_key] < r[total_key]
    assert r["truncated"] is True


def test_oversized_first_snippet_does_not_stall_pagination(fake_mod_root):
    path = fake_mod_root / "events" / "long.txt"
    path.write_text("focus = TST_long # " + "x" * 100_000 + "\nfocus = TST_long\n")
    first = find_references(fake_mod_root, "focus", "TST_long", snippet_chars=100_000)
    assert first["returned"] == 1
    assert first["matches"][0]["snippet_truncated"] is True
    assert first["truncated"] is True
    assert mcp_result_size(first) <= 100_000
    last = find_references(fake_mod_root, "focus", "TST_long", offset=first["returned"])
    assert last["returned"] == 1
    assert last["matches"][0]["line"] == 2
    assert not last["truncated"]


def test_find_references_offset_paginates(fake_mod_root):
    """`offset` skips ahead in the match list."""
    page_one = find_references(fake_mod_root, "focus", "TST_root", limit=1, offset=0)
    page_two = find_references(fake_mod_root, "focus", "TST_root", limit=1, offset=1)
    assert page_one["matches"][0] != page_two["matches"][0]
    # Both pages report the same total.
    assert page_one["total"] == page_two["total"]


def test_find_references_files_only_mode(fake_mod_root):
    """`files_only=True` collapses to a unique file list with hit counts."""
    r = find_references(fake_mod_root, "loc", "TST_root", files_only=True)
    assert r["ok"]
    assert r["mode"] == "files_only"
    assert "files" in r
    for entry in r["files"]:
        assert "file" in entry and "hits" in entry
        assert entry["hits"] >= 1


def test_find_references_snippet_chars_clip(fake_mod_root):
    """`snippet_chars` clips the per-match line snippet."""
    r = find_references(fake_mod_root, "focus", "TST_root", snippet_chars=5)
    for m in r["matches"]:
        assert len(m["snippet"]) <= 5


def test_find_references_scans_submod_then_vanilla_roots(fake_mod_root, tmp_path):
    submod = tmp_path / "Overlay"
    vanilla = tmp_path / "Vanilla"
    for root, name, filename in (
        (submod, "submod", "overlay.txt"),
        (vanilla, "vanilla", "vanilla.txt"),
    ):
        focus_dir = root / "common" / "national_focus"
        focus_dir.mkdir(parents=True)
        (focus_dir / filename).write_text(f"focus = TST_{name}_ref\n", encoding="utf-8")

    vanilla_hit = find_references(
        fake_mod_root,
        "focus",
        "TST_vanilla_ref",
        include_vanilla=True,
        vanilla_path=vanilla,
        submod_root=submod,
    )
    assert vanilla_hit["ok"]
    assert vanilla_hit["total"] == 1
    assert vanilla_hit["matches"][0]["file"] == "common/national_focus/vanilla.txt"
    assert "TST_vanilla_ref" in vanilla_hit["matches"][0]["snippet"]

    without_vanilla = find_references(
        fake_mod_root,
        "focus",
        "TST_vanilla_ref",
        vanilla_path=vanilla,
        submod_root=submod,
    )
    assert without_vanilla["total"] == 0


def test_find_references_skips_files_shadowed_by_higher_priority_root(fake_mod_root, tmp_path):
    submod = tmp_path / "Overlay"
    vanilla = tmp_path / "Vanilla"
    rel = Path("common/national_focus/shadow.txt")
    for root, text in (
        (fake_mod_root, "focus = TST_shadow_ref\n"),
        (submod, "focus = TST_other\n"),
        (vanilla, "focus = TST_shadow_ref\n"),
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")

    for files_only in (False, True):
        result = find_references(
            fake_mod_root,
            "focus",
            "TST_shadow_ref",
            include_vanilla=True,
            vanilla_path=vanilla,
            submod_root=submod,
            files_only=files_only,
        )
        assert result["ok"]
        assert result.get("total", result.get("total_files")) == 0


def test_find_references_files_only_does_not_merge_shadowed_counts(fake_mod_root, tmp_path):
    submod = tmp_path / "Overlay"
    rel = Path("common/national_focus/shadow.txt")
    for root, text in (
        (fake_mod_root, "focus = TST_dup\n"),
        (submod, "focus = TST_dup\nfocus = TST_dup\n"),
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")

    result = find_references(fake_mod_root, "focus", "TST_dup", submod_root=submod, files_only=True)

    assert result["files"] == [{"file": "common/national_focus/shadow.txt", "hits": 2}]


@pytest.mark.parametrize(
    ("kind", "target"),
    [
        ("country_tag", "TST"),
        ("character", "TST_test_character"),
        ("trait", "TST_test_trait"),
        ("scripted_effect", "TST_test_effect"),
        ("scripted_trigger", "TST_test_trigger"),
    ],
)
def test_find_references_supports_definition_kinds(fake_mod_root, kind, target):
    scope = fake_mod_root / "common" / "national_focus" / "TST_new_refs.txt"
    scope.write_text(
        """focus_tree = {
    focus = {
        id = TST_new_refs
        original_tag = TST
        character = TST_test_character
        add_trait = TST_test_trait
        TST_test_effect = {}
        TST_test_trigger = {}
    }
}
""",
        encoding="utf-8",
    )

    result = find_references(fake_mod_root, kind, target)

    assert result["ok"]
    assert result["total"] >= 1


def test_find_references_stops_scanning_at_the_cap(fake_mod_root, tmp_path):
    # The cap is fifty times the page, and never under 5000 matches.
    submod = tmp_path / "Overlay"
    hot = submod / "common" / "national_focus" / "hot.txt"
    hot.parent.mkdir(parents=True)
    hot.write_text("focus = TST_hot\n" * 5001, encoding="utf-8")
    (fake_mod_root / "common" / "national_focus" / "more.txt").write_text(
        "focus = TST_hot\n", encoding="utf-8"
    )

    result = find_references(fake_mod_root, "focus", "TST_hot", submod_root=submod)

    assert result["scan_truncated"] is True
    assert result["total"] == 5000
    assert result["truncated"] is True


def test_find_references_skips_a_directory_named_like_a_script(fake_mod_root):
    (fake_mod_root / "common" / "national_focus" / "folder.txt").mkdir()
    (fake_mod_root / "common" / "national_focus" / "last_line.txt").write_text(
        "focus = TST_last_line", encoding="utf-8"
    )

    result = find_references(fake_mod_root, "focus", "TST_last_line")

    # The match is on a final line with no newline after it.
    assert [m["snippet"] for m in result["matches"]] == ["focus = TST_last_line"]


def _idea_mod(tmp_path: Path) -> Path:
    path = tmp_path / "common" / "national_focus" / "tst.txt"
    path.parent.mkdir(parents=True)
    path.write_text(
        "a = {\n"
        "\tadd_ideas = TST_spirit\n"
        "\tif = { limit = { has_idea = TST_spirit } remove_ideas = TST_spirit }\n"
        "\tswap_ideas = { remove_idea = TST_old add_idea = TST_spirit }\n"
        "\tadd_timed_idea = { idea = TST_spirit days = 30 }\n"
        "}\n",
        encoding="utf-8",
    )
    return tmp_path


def test_find_references_labels_and_counts_each_action(tmp_path):
    r = find_references(_idea_mod(tmp_path), "idea", "TST_spirit")

    assert [(m["line"], m["action"]) for m in r["matches"]] == [
        (2, "adds"),
        (3, "checks"),
        (3, "removes"),
        (4, "swaps"),
        (5, "adds"),
    ]
    assert r["by_action"] == {"adds": 2, "checks": 1, "removes": 1, "swaps": 1}
    assert r["by_keyword"] == {
        "add_idea": 1,
        "add_ideas": 1,
        "add_timed_idea": 1,
        "has_idea": 1,
        "remove_ideas": 1,
    }


def test_find_references_counts_idea_lists_and_completed_focus_checks(tmp_path):
    path = tmp_path / "history" / "countries" / "TST.txt"
    path.parent.mkdir(parents=True)
    path.write_text("add_ideas = {\n\tTST_other\n\tTST_spirit\n}\n", encoding="utf-8")
    path = tmp_path / "common" / "decisions" / "tst.txt"
    path.parent.mkdir(parents=True)
    path.write_text("a = { visible = { has_completed_focus = TST_root } }\n", encoding="utf-8")

    ideas = find_references(tmp_path, "idea", "TST_spirit")
    focuses = find_references(tmp_path, "focus", "TST_root")

    assert [(m["line"], m["action"]) for m in ideas["matches"]] == [(3, "adds")]
    assert focuses["by_action"] == {"checks": 1}


def test_find_references_tells_an_event_definition_from_a_call(tmp_path):
    path = tmp_path / "events" / "tst.txt"
    path.parent.mkdir(parents=True)
    path.write_text(
        "country_event = {\n\tid = TST.1\n\toption = {\n"
        "\t\tcountry_event = { id = TST.1 days = 5 }\n\t}\n}\n",
        encoding="utf-8",
    )

    r = find_references(tmp_path, "event", "TST.1")

    assert [(m["line"], m["action"]) for m in r["matches"]] == [(1, "mention"), (4, "fires")]
    assert r["by_keyword"] == {"country_event": 1}


@pytest.mark.parametrize("files_only", [False, True])
def test_find_references_filters_by_action_and_keeps_every_count(tmp_path, files_only):
    r = find_references(
        _idea_mod(tmp_path), "idea", "TST_spirit", action="adds", files_only=files_only
    )

    assert r["action"] == "adds"
    assert r["by_action"]["checks"] == 1
    if files_only:
        assert r["files"] == [{"file": "common/national_focus/tst.txt", "hits": 2}]
    else:
        assert r["total"] == 2 and {m["action"] for m in r["matches"]} == {"adds"}


def test_find_references_rejects_an_unknown_action(tmp_path):
    r = find_references(_idea_mod(tmp_path), "idea", "TST_spirit", action="deletes")

    assert r["ok"] is False and "adds" in r["error"]


@pytest.mark.parametrize(
    ("keyword", "label"),
    [
        (None, "mention"),
        ("set_country_flag", "adds"),
        ("clr_global_flag", "removes"),
        ("modify_country_flag", "changes"),
        ("add_to_variable", "changes"),
        ("check_variable", "checks"),
        ("original_tag", "checks"),
        ("target_tag", "other"),
        ("country_event", "fires"),
        ("focus", "checks"),
        ("traits", "adds"),
        ("trait", "other"),
    ],
)
def test_action_labels(keyword, label):
    assert refs_module._action(keyword) == label


def _script(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return root


@pytest.mark.parametrize(
    ("kind", "script", "label"),
    [
        ("decision", "has_active_mission = TST_x", "checks"),
        ("decision", "has_decision = TST_x", "checks"),
        ("decision", "activate_mission = TST_x", "adds"),
        ("decision", "activate_mission_tooltip = TST_x", "adds"),
        ("decision", "add_days_mission_timeout = { mission = TST_x days = 5 }", "other"),
        ("decision", "add_days_remove = { decision = TST_x days = 5 }", "other"),
        ("decision", "remove_mission = TST_x", "removes"),
        ("decision", "remove_decision_on_cooldown = TST_x", "removes"),
        ("decision", "unlock_decision_category_tooltip = TST_x", "adds"),
        ("focus", "relative_position_id = TST_x", "other"),
        ("focus", "ai_national_focuses = { TST_a TST_x TST_b }", "other"),
        ("focus", "focus_factors = { TST_a = 5 TST_x = 10 }", "other"),
        ("focus", "shortcut = { name = TST_name target = TST_x }", "other"),
        ("focus", "has_shine_effect_on_focus = TST_x", "checks"),
        ("focus", "activate_shine_on_focus = TST_x", "adds"),
        ("focus", "deactivate_shine_on_focus = TST_x", "removes"),
        ("focus", "shared_focus = TST_x", "other"),
        ("event", "random_events = { 100 = 0 50 = TST_x }", "fires"),
        ("event", "on_win = TST_x", "fires"),
        ("event", "on_lose = TST_x", "fires"),
        ("event", "on_cancel = TST_x", "fires"),
        ("idea", "modify_timed_idea = { idea = TST_x days = 5 }", "changes"),
        ("idea", "show_ideas_tooltip = TST_x", "other"),
        ("idea", "ideas = { TST_a TST_x }", "other"),
        ("idea", "ideas = { TST_a = 5 TST_x = 10 }", "other"),
        ("idea", "set_temp_variable = { law = token:TST_x }", "other"),
        ("flag", "has_project_flag = TST_x", "checks"),
        ("flag", "set_project_flag = TST_x", "adds"),
        ("flag", "set_unit_leader_flag = { flag = TST_x days = 5 }", "adds"),
        ("flag", "clr_mio_flag = TST_x", "removes"),
        ("flag", "set_country_flag = { days = 5 flag = TST_x }", "adds"),
        ("scripted_gui", "ai_test_parent = TST_x", "other"),
        ("character", "can_be_country_leader = TST_x", "checks"),
        ("character", "deactivate_advisor = TST_x", "removes"),
        ("character", "TST_x = { set_nationality = TST }", "mention"),
        ("trait", "swap_ruler_traits = { remove = TST_a add = TST_x }", "swaps"),
        ("trait", "add_random_trait = { TST_a TST_x }", "adds"),
        ("trait", "parent = TST_x", "other"),
        ("trait", "any_parent = { TST_a TST_x }", "other"),
        ("trait", "trait_xp_factor = { TST_x = 0.5 }", "other"),
        ("scripted_effect", "TST_x = yes", "mention"),
        ("country_tag", "TST_x = { country_event = TST_x.1 }", "mention"),
        ("country_tag", "country_exists = TST_x", "mention"),
        ("country_tag", "check_variable = { TST_x.treasury > 1 }", "mention"),
        ("country_tag", "change_tag = TST_x", "adds"),
    ],
)
def test_find_references_knows_every_script_form(tmp_path, kind, script, label):
    root = _script(tmp_path, "common/scripted_effects/forms.txt", f"{script}\nx = TST_x_2\n")

    found = find_references(root, kind, "TST_x")

    assert [(m["line"], m["action"]) for m in found["matches"]] == [(1, label)]


@pytest.mark.parametrize(
    ("script", "labels"),
    [
        ("set_variable = { TST_x = 5 }", ["adds"]),
        ("set_variable = { TST_x^0 = 5 }", ["adds"]),
        ("set_variable = { array^3.TST_x = 5 }", ["adds"]),
        ("set_variable = { array^TST_x = 5 }", ["mention"]),
        ("set_variable = { other = opinion@TST_x }", ["mention"]),
        ("set_variable = { opinion@TST_x = 5 }", ["mention"]),
        ("set_temp_variable_to_random = { var = TST_x max = 5 }", ["adds"]),
        ("add_to_temp_variable = { ROOT.TST_x = 5 }", ["changes"]),
        ("subtract_from_temp_variable = { TST_x = 5 }", ["changes"]),
        ("multiply_temp_variable = { TST_x = 5 }", ["changes"]),
        ("round_variable = TST_x", ["changes"]),
        ("clamp_temp_variable = { var = TST_x min = 1 max = TST_x }", ["changes", "mention"]),
        ("clear_variable = TST_x", ["removes"]),
        ("check_variable = { TST_x > 5 }", ["checks"]),
        ("check_variable = { tooltip = TST_tt var:other.TST_x < 5 }", ["checks"]),
        ("check_variable = { other > TST_x }", ["mention"]),
        ("has_variable = TST.TST_x", ["checks"]),
        ("is_in_array = { array = TST_x value = 5 }", ["checks"]),
        ("add_to_array = { TST_x = 5 }", ["changes"]),
        ("remove_from_temp_array = { TST_x = 5 }", ["changes"]),
        ("clear_array = TST_x", ["removes"]),
        ("factor = TST_x", ["mention"]),
        ("var:TST_x = { add_stability = 1 }", ["mention"]),
        ("days = var:ROOT.TST_x", ["mention"]),
        ("days = event_target:target.TST_x", ["mention"]),
        ('log = "[?TST_x] and [?ROOT.TST_x|0]"', ["mention", "mention"]),
        # The same name for something else.
        ("random_list = { TST_x = { add_stability = 1 } }", []),
        ("option = { name = TST_x }", []),
        ("factor = @TST_x", []),
        ("custom_effect_tooltip = TST_x", []),
        ("set_country_flag = TST_x", []),
        ("country_event = TST_x.1", []),
        ('log = "TST_x"', ["mention"]),
        ('log = "the TST_x"', []),
    ],
)
def test_find_references_knows_every_variable_form(tmp_path, script, labels):
    root = _script(tmp_path, "common/scripted_effects/forms.txt", script)

    found = find_references(root, "variable", "TST_x")

    assert [m["action"] for m in found["matches"]] == labels


@pytest.mark.parametrize(
    ("kind", "rel", "script"),
    [
        ("sprite", "events/tst.txt", "picture = TST_x"),
        ("sprite", "portraits/tst.txt", 'army = { male = { "TST_x" } }'),
        ("sprite", "history/countries/TST.txt", "picture = TST_x"),
        ("event", "common/scripted_guis/tst.txt", "country_event = { id = TST_x }"),
        ("event", "common/operations/tst.txt", "country_event = TST_x"),
        ("focus", "common/scripted_guis/tst.txt", "complete_national_focus = TST_x"),
        ("focus", "common/ai_strategy_plans/tst.txt", "ai_national_focuses = { TST_x }"),
        ("decision", "common/ai_strategy/tst.txt", "has_decision = TST_x"),
        ("idea", "common/military_industrial_organization/tst.txt", "has_idea = TST_x"),
        ("idea", "tests/tst.txt", "add_ideas = TST_x"),
        ("flag", "common/on_actions/tst.txt", "set_country_flag = TST_x"),
        ("flag", "map/adjacency_rules.txt", "has_country_flag = TST_x"),
        ("flag", "gfx/army_icons/tst.txt", "has_country_flag = TST_x"),
        ("variable", "common/dynamic_modifiers/tst.txt", "stability_factor = TST_x"),
        ("variable", "interface/tst.gui", 'text = "[?TST_x]"'),
        ("variable", "localisation/english/tst_l_english.yml", ' key:0 "a [?TST_x|0]"'),
        ("country_tag", "common/ai_strategy/tst.txt", "id = TST_x"),
        ("country_tag", "common/scripted_localisation/tst.txt", "tag = TST_x"),
        ("character", "common/scripted_guis/tst.txt", "has_character = TST_x"),
        ("trait", "common/technologies/tst.txt", "has_trait = TST_x"),
        ("ai_strategy", "common/on_actions/tst.txt", "ai_strategy = TST_x"),
        ("scripted_gui", "history/countries/TST.txt", "scripted_gui = TST_x"),
        ("scripted_effect", "common/operations/tst.txt", "TST_x = yes"),
        ("scripted_trigger", "common/raids/tst.txt", "TST_x = yes"),
        ("loc", "interface/tst.gui", 'text = "TST_x"'),
        ("loc", "common/operations/tst.txt", "name = TST_x"),
        ("idea", "common/synchronized_dynamic_tokens/tst.txt", "TST_a\nTST_x\n"),
    ],
)
def test_find_references_reads_every_script_folder(tmp_path, kind, rel, script):
    found = find_references(_script(tmp_path, rel, script), kind, "TST_x")

    assert [m["file"] for m in found["matches"]] == [rel]


def test_find_references_shows_the_line_with_the_name(tmp_path):
    root = _script(
        tmp_path,
        "events/tst.txt",
        "country_event = {\n\tid = TST_x\n}\n"
        "a = {\n\tcountry_event = {\n\t\tid = TST_x\n\t}\n"
        "\trandom_events = {\n\t\t50 = 0\n\t\t50 = TST_x\n\t}\n}\n",
    )

    found = find_references(root, "event", "TST_x")

    # An event starts where its block opens.
    assert [(m["line"], m["snippet"]) for m in found["matches"]] == [
        (1, "country_event = {"),
        (6, "id = TST_x"),
        (10, "50 = TST_x"),
    ]


def test_find_references_lists_files_by_path(tmp_path):
    paths = ["common/b/z.txt", "common/b.txt", "common/a.txt", "events/a.txt"]
    for rel in paths:
        _script(tmp_path, rel, "has_idea = TST_x")

    found = find_references(tmp_path, "idea", "TST_x")

    assert [m["file"] for m in found["matches"]] == sorted(paths)
