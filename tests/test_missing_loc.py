from __future__ import annotations

import os

import pytest

from md_mcp.config import Settings
from md_mcp.generators import missing_loc
from md_mcp.indexes import DecisionCategoryIndex, EventIndex, FocusIndex, LocalisationIndex
from md_mcp.util.response import BUDGET_BYTES, mcp_result_size


def _tool(fake_mod_root, cache_dir):
    settings = Settings(
        mod_root=fake_mod_root,
        vanilla_path=None,
        cache_dir=cache_dir,
        validator_mode="isolated",
        default_lang="en",
    )
    return lambda **kwargs: missing_loc.generate_missing_loc_tool(
        settings,
        FocusIndex(fake_mod_root, cache_dir, None),
        EventIndex(fake_mod_root, cache_dir, None),
        LocalisationIndex(fake_mod_root, cache_dir, None, langs=("en",)),
        DecisionCategoryIndex(fake_mod_root, cache_dir),
        **kwargs,
    )


def test_generate_missing_loc_omits_existing_keys_and_returns_complete_text(
    fake_mod_root, cache_dir
):
    tool = _tool(fake_mod_root, cache_dir)

    result = tool(focus_ids=["TST_root"], event_ids=["TestnsNews.42"])

    assert result["ok"] is True
    assert result["complete"] is True
    assert result["partial"] is False
    assert result["total"] == 3
    assert [entry["key"] for entry in result["loc_yml_keys"]] == [
        "TestnsNews.42.a",
        "TestnsNews.42.d",
        "TestnsNews.42.t",
    ]
    assert "TST_root:" not in result["txt"]
    assert "TestnsNews.42.t:" in result["txt"]


def test_focus_placeholder_title_matches_on_both_routes(fake_mod_root, cache_dir):
    focus_file = fake_mod_root / "common" / "national_focus" / "titles.txt"
    focus_file.write_text(
        "focus_tree = {\n\tid = titles_tree\n\tfocus = { id = TST_idf_modernization }\n}\n",
        encoding="utf-8",
    )
    tool = _tool(fake_mod_root, cache_dir)

    by_id = tool(focus_ids=["TST_idf_modernization"])
    by_file = tool(file="common/national_focus/titles.txt")

    for result in (by_id, by_file):
        assert 'TST_idf_modernization: "Idf Modernization"' in result["txt"]


@pytest.mark.parametrize("target_root", ["vanilla", "mod", "submod"])
def test_file_route_target_metadata_uses_mod_and_submod_only(
    fake_mod_root, cache_dir, tmp_path, target_root
):
    vanilla = tmp_path / "vanilla"
    submod = tmp_path / "submod"
    relative = "localisation/english/target_roots_l_english.yml"
    vanilla_target = vanilla / relative
    vanilla_target.parent.mkdir(parents=True)
    original = b'\xef\xbb\xbfl_english:\n vanilla_key:0 "Vanilla"\n'
    vanilla_target.write_bytes(original)
    target = {"vanilla": vanilla, "mod": fake_mod_root, "submod": submod}[target_root] / relative
    if target_root != "vanilla":
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(original)
    source = fake_mod_root / "common/national_focus/target_roots.txt"
    source.write_text("focus_tree = { focus = { id = TST_target_roots x = 0 y = 0 } }")
    settings = Settings(
        mod_root=fake_mod_root,
        vanilla_path=vanilla,
        submod_root=submod,
        cache_dir=cache_dir,
        validator_mode="isolated",
        default_lang="en",
    )

    result = missing_loc.generate_missing_loc_tool(
        settings,
        FocusIndex(fake_mod_root, cache_dir, vanilla, submod_root=submod),
        EventIndex(fake_mod_root, cache_dir, vanilla, submod_root=submod),
        LocalisationIndex(fake_mod_root, cache_dir, vanilla, langs=("en",), submod_root=submod),
        DecisionCategoryIndex(fake_mod_root, cache_dir, vanilla, submod_root=submod),
        file="common/national_focus/target_roots.txt",
        target_file=relative,
    )

    existing = target_root != "vanilla"
    assert result["ok"] is True
    assert result["target_exists"] is existing
    assert result["bom_prefix"] is not existing
    assert result["txt"].startswith("\ufeffl_english:") is not existing
    assert vanilla_target.read_bytes() == original
    if existing:
        assert target.read_bytes() == original
    else:
        assert not (fake_mod_root / relative).exists()
        assert not (submod / relative).exists()


def test_file_route_validates_selector_and_language_arguments(fake_mod_root, cache_dir):
    tool = _tool(fake_mod_root, cache_dir)

    assert tool()["error"] == "Provide file=, focus_ids= or event_ids=."
    assert tool(target_file="localisation/english/new_l_english.yml")["error"] == (
        "target_file= requires file=."
    )
    assert tool(file="common/national_focus/test.txt", lang="de")["error"].endswith("(lang='en').")
    mixed = tool(file="common/national_focus/test.txt", focus_ids=["TST_root"])
    assert mixed["error"] == "Use file= or focus_ids=/event_ids=, not both."


def test_file_route_reports_missing_unreadable_and_unsupported_sources(
    fake_mod_root, cache_dir, monkeypatch
):
    tool = _tool(fake_mod_root, cache_dir)
    assert tool(file="common/national_focus/missing.txt")["error"].startswith(
        "Source file not found"
    )

    source = fake_mod_root / "common" / "national_focus" / "bad_parse.txt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("focus_tree = { }", encoding="utf-8")
    monkeypatch.setattr(
        missing_loc,
        "parse_cached",
        lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("fixture parse error")),
    )
    assert tool(file="common/national_focus/bad_parse.txt")["error"] == (
        "Could not parse source file (ValueError)."
    )
    monkeypatch.undo()

    unsupported = fake_mod_root / "common" / "scripted_effects" / "unsupported.txt"
    unsupported.parent.mkdir(parents=True, exist_ok=True)
    unsupported.write_text("effect = { add_stability = 0.1 }", encoding="utf-8")
    assert tool(file="common/scripted_effects/unsupported.txt")["error"].startswith(
        "Source file type is unsupported"
    )


def test_file_route_marks_missing_event_fields_partial(fake_mod_root, cache_dir):
    source = fake_mod_root / "events" / "missing_fields_route.txt"
    source.write_text(
        "add_namespace = TST\ncountry_event = { id = TST.4 title = TST.4.t }",
        encoding="utf-8",
    )
    result = _tool(fake_mod_root, cache_dir)(file="events/missing_fields_route.txt")
    assert result["complete"] is False
    assert result["partial"] is True
    assert result["failures"] == ["event:TST.4: desc localisation key is missing"]


def test_file_route_skips_target_keys_and_derives_header_and_bom(fake_mod_root, cache_dir):
    source = fake_mod_root / "common" / "national_focus" / "file_route.txt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "focus_tree = { id = TST_file_route country = { factor = 0 } "
        "focus = { id = TST_file_route_new x = 0 y = 0 } }\n",
        encoding="utf-8",
    )
    target = fake_mod_root / "localisation" / "english" / "file_route_l_english.yml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text('\ufeffl_english:\n TST_file_route_new: "Already here"\n', encoding="utf-8")

    result = _tool(fake_mod_root, cache_dir)(
        file="common/national_focus/file_route.txt",
        target_file="localisation/english/file_route_l_english.yml",
    )
    assert result["ok"] is True
    assert result["target_exists"] is True
    assert result["bom_prefix"] is False
    assert result["txt"].startswith("l_english:") is False
    assert " TST_file_route_new:" not in result["txt"]
    assert "TST_file_route_new_desc" in result["txt"]
    assert (
        target.read_text(encoding="utf-8-sig")
        == 'l_english:\n TST_file_route_new: "Already here"\n'
    )

    new_result = _tool(fake_mod_root, cache_dir)(file="common/national_focus/file_route.txt")
    assert new_result["bom_prefix"] is True
    assert new_result["txt"].startswith("\ufeffl_english:")


def test_file_route_validates_and_reads_target_paths(fake_mod_root, cache_dir):
    source = fake_mod_root / "common" / "national_focus" / "target_path_route.txt"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "focus_tree = { id = TST_target_route focus = { id = TST_target_route x = 0 y = 0 } }",
        encoding="utf-8",
    )
    tool = _tool(fake_mod_root, cache_dir)

    invalid_name = tool(file="common/national_focus/target_path_route.txt", target_file="loc.yml")
    assert invalid_name["error"].startswith("target_file must be an English localisation path")

    escapes = tool(
        file="common/national_focus/target_path_route.txt",
        target_file="localisation/english/../../../outside_l_english.yml",
    )
    assert escapes["error"] == "target_file escapes configured content roots."

    new_target = tool(
        file="common/national_focus/target_path_route.txt",
        target_file="localisation/english/new_l_english.yml",
    )
    assert new_target["ok"] is True
    assert new_target["target_exists"] is False
    assert new_target["bom_prefix"] is True

    directory_target = fake_mod_root / "localisation" / "english" / "directory_l_english.yml"
    directory_target.mkdir(parents=True)
    unreadable = tool(
        file="common/national_focus/target_path_route.txt",
        target_file="localisation/english/directory_l_english.yml",
    )
    reason = "PermissionError" if os.name == "nt" else "IsADirectoryError"
    assert unreadable["error"] == f"Could not read target localisation file ({reason})."


@pytest.mark.parametrize(
    ("relative", "text", "expected"),
    [
        (
            "common/ideas/route_ideas.txt",
            "ideas = { political = { TST_new_idea = { picture = generic_idea } } }",
            "TST_new_idea_desc",
        ),
        (
            "common/decisions/route_decisions.txt",
            "route_category = { TST_new_decision = { cost = 10 } }",
            "TST_new_decision_desc",
        ),
        (
            "common/decisions/categories/route_categories.txt",
            "route_category = { icon = GFX_decision }",
            "route_category_desc",
        ),
    ],
)
def test_file_route_supports_idea_decision_and_category_keys(
    fake_mod_root, cache_dir, relative, text, expected
):
    source = fake_mod_root / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(text, encoding="utf-8")
    result = _tool(fake_mod_root, cache_dir)(file=relative)
    assert result["ok"] is True
    assert expected in result["txt"]


@pytest.mark.parametrize(
    ("relative", "text", "expected"),
    [
        (
            "common/ideas/tiers.txt",
            "ideas = { country = {"
            " TST_a_1 = { name = TST_a picture = x } TST_a_2 = { name = TST_a picture = x } } }",
            ["TST_a", "TST_a_desc"],
        ),
        (
            "common/decisions/tiers.txt",
            "TST_cat = { TST_b_1 = { name = TST_b cost = 1 } TST_c = { desc = TST_shared } }",
            ["TST_b", "TST_b_desc", "TST_c", "TST_cat", "TST_cat_desc", "TST_shared"],
        ),
    ],
)
def test_file_route_uses_the_keys_a_definition_names(
    fake_mod_root, cache_dir, relative, text, expected
):
    source = fake_mod_root / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(text, encoding="utf-8")
    result = _tool(fake_mod_root, cache_dir)(file=relative)
    assert [entry["key"] for entry in result["loc_yml_keys"]] == expected


@pytest.mark.parametrize(
    ("relative", "text"),
    [
        ("events/hidden_only.txt", "country_event = { id = TST.9 hidden = yes }"),
        (
            "common/ideas/hidden_only.txt",
            "ideas = { hidden_ideas = { TST_flag = { picture = x } } }",
        ),
    ],
)
def test_a_file_the_player_never_sees_needs_no_keys(fake_mod_root, cache_dir, relative, text):
    source = fake_mod_root / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(text, encoding="utf-8")
    result = _tool(fake_mod_root, cache_dir)(file=relative)
    assert (result["ok"], result["total"], result["complete"]) == (True, 0, True)


def test_an_event_without_any_key_reports_what_is_missing(fake_mod_root, cache_dir):
    (fake_mod_root / "events" / "bare.txt").write_text(
        "country_event = { id = TST.10 }", encoding="utf-8"
    )
    result = _tool(fake_mod_root, cache_dir)(file="events/bare.txt")
    assert (result["ok"], result["complete"]) == (True, False)
    assert result["failures"] == [
        "event:TST.10: title localisation key is missing",
        "event:TST.10: desc localisation key is missing",
    ]


@pytest.mark.parametrize("limit", [0, -1])
def test_nonpositive_limit_cannot_repeat_a_page(fake_mod_root, cache_dir, limit):
    tool = _tool(fake_mod_root, cache_dir)
    for scope in ({"file": "events/test_events.txt"}, {"event_ids": ["TestnsNews.42"]}):
        assert tool(**scope, limit=limit) == {"ok": False, "error": "limit must be positive"}


def test_ai_only_decisions_and_categories_need_no_keys(fake_mod_root, cache_dir):
    decisions = fake_mod_root / "common/decisions"
    categories = decisions / "categories"
    categories.mkdir(exist_ok=True)
    (categories / "hidden.txt").write_text("hidden = { allowed = { is_ai = yes } }")
    (decisions / "gates.txt").write_text(
        "hidden = { inherited = { cost = 1 } }\n"
        "shown = { direct = { visible = { is_ai = yes } } "
        "ai = { available = { is_ai = yes } } "
        "human = { visible = { NOT = { is_ai = yes } } } }"
    )
    tool = _tool(fake_mod_root, cache_dir)
    assert tool(file="common/decisions/categories/hidden.txt")["total"] == 0
    result = tool(file="common/decisions/gates.txt")
    assert [item["key"] for item in result["loc_yml_keys"]] == [
        "human",
        "human_desc",
        "shown",
        "shown_desc",
    ]


def test_file_kind_ignores_folders_above_the_mod(tmp_path, cache_dir):
    mod = tmp_path / "events" / "mod"
    source = mod / "common" / "decisions" / "d.txt"
    source.parent.mkdir(parents=True)
    source.write_text("TST_cat = { TST_d = { cost = 1 } }", encoding="utf-8")
    result = _tool(mod, cache_dir)(file="common/decisions/d.txt")
    assert "TST_d" in result["txt"]
    assert _tool(mod, cache_dir)(file=str(source))["txt"] == result["txt"]


def test_file_route_rejects_invalid_target_path(fake_mod_root, cache_dir):
    source = fake_mod_root / "events" / "route_event.txt"
    source.write_text(
        "add_namespace = TST\ncountry_event = { id = TST.1 title = TST.1.t desc = TST.1.d }",
        encoding="utf-8",
    )
    result = _tool(fake_mod_root, cache_dir)(
        file="events/route_event.txt", target_file="../outside_l_english.yml"
    )
    assert result["ok"] is False


def test_file_route_marks_non_scalar_event_and_offset_results_partial(fake_mod_root, cache_dir):
    source = fake_mod_root / "events" / "partial_route.txt"
    source.write_text(
        "add_namespace = TST\ncountry_event = { id = TST.2 "
        "title = { trigger = { has_war = yes } } desc = TST.2.d "
        "option = { name = { text = TST.2.a } } }",
        encoding="utf-8",
    )
    result = _tool(fake_mod_root, cache_dir)(file="events/partial_route.txt", offset=1)
    assert result["complete"] is False
    assert result["partial"] is True
    assert any("no scalar or text key" in item for item in result["failures"])


def test_file_route_skips_scripted_localisation_calls(fake_mod_root, cache_dir):
    source = fake_mod_root / "events" / "scripted_loc_route.txt"
    source.write_text(
        "add_namespace = TST\n"
        "country_event = { id = TST.3 "
        'title = { trigger = { has_war = yes } text = "[GetTitle]" } '
        'desc = TST.3.d option = { name = "[GetOption]" } }',
        encoding="utf-8",
    )
    result = _tool(fake_mod_root, cache_dir)(file="events/scripted_loc_route.txt")
    assert result["ok"] is True
    assert result["complete"] is True
    assert "[GetTitle]" not in result["txt"]
    assert "[GetOption]" not in result["txt"]
    assert "TST.3.d" in result["txt"]


def test_literal_text_is_not_a_missing_key(fake_mod_root, cache_dir):
    (fake_mod_root / "events" / "literal.txt").write_text(
        'country_event = { id = Testns.31 title = "5.5 Magnitude Earthquake!" '
        "desc = Testns.31.d option = { name = Testns.31.a } }",
        encoding="utf-8",
    )
    tool = _tool(fake_mod_root, cache_dir)

    for result in (tool(file="events/literal.txt"), tool(event_ids=["Testns.31"])):
        assert result["complete"] is True
        assert [entry["key"] for entry in result["loc_yml_keys"]] == ["Testns.31.a", "Testns.31.d"]


def _write_focus_file(root, count):
    ids = [f"TST_paged_focus_{number:04}" for number in range(count)]
    body = "\n".join(f"\tfocus = {{ id = {ident} x = 0 y = 0 }}" for ident in ids)
    path = root / "common" / "national_focus" / "paged.txt"
    path.write_text(f"focus_tree = {{\n\tid = paged_tree\n{body}\n}}\n", encoding="utf-8")
    return ids, "common/national_focus/paged.txt"


@pytest.mark.parametrize("route", ["file", "ids"])
def test_pages_join_into_one_file_with_every_key_once(fake_mod_root, cache_dir, route):
    ids, relpath = _write_focus_file(fake_mod_root, 1200)
    scope = {"file": relpath} if route == "file" else {"focus_ids": ids, "bom_prefix": True}
    tool = _tool(fake_mod_root, cache_dir)

    pages, offset = [], 0
    while offset is not None:
        # The limit is far past what one response holds, so the size decides every page.
        page = tool(**scope, limit=5000, offset=offset)
        assert mcp_result_size(page) <= BUDGET_BYTES
        assert page["returned"] == page["txt"].count(': "')
        assert page["total"] == 2400
        assert page["complete"] is False and page["partial"] is True
        assert page["bom_prefix"] is (offset == 0)
        assert page["truncated"] is page["txt_truncated"] is (page["next_offset"] is not None)
        pages.append(page)
        offset = page["next_offset"]

    header, *lines = "".join(page["txt"] for page in pages).splitlines()
    assert len(pages) > 1
    assert header == "\ufeffl_english:"
    assert [line.split(":")[0].strip() for line in lines] == sorted(
        key for ident in ids for key in (ident, f"{ident}_desc")
    )


def test_key_list_is_left_out_before_any_text(fake_mod_root, cache_dir):
    _, relpath = _write_focus_file(fake_mod_root, 250)

    result = _tool(fake_mod_root, cache_dir)(file=relpath, limit=500)

    assert result["loc_yml_keys_dropped"] == 500 and "loc_yml_keys" not in result
    assert result["returned"] == result["total"] == result["txt"].count(': "') == 500
    assert result["truncated"] is result["txt_truncated"] is False
    assert result["complete"] is True


def test_limit_and_offset_select_one_page(fake_mod_root, cache_dir):
    _, relpath = _write_focus_file(fake_mod_root, 2)
    tool = _tool(fake_mod_root, cache_dir)

    first = tool(file=relpath, limit=3)
    last = tool(file=relpath, limit=3, offset=first["next_offset"])

    assert [len(page["loc_yml_keys"]) for page in (first, last)] == [3, 1]
    assert [page["next_offset"] for page in (first, last)] == [3, None]
    assert [page["txt_truncated"] for page in (first, last)] == [False, False]
    assert "Get every page before writing one" in first["note"]
    assert last["txt"] == ' TST_paged_focus_0001_desc: "TODO: focus description."\n'


def test_a_key_no_response_can_hold_is_an_error(fake_mod_root, cache_dir):
    path = fake_mod_root / "common" / "national_focus" / "huge.txt"
    path.write_text(f"focus_tree = {{ focus = {{ id = TST_{'x' * 90_000} }} }}", encoding="utf-8")

    result = _tool(fake_mod_root, cache_dir)(file="common/national_focus/huge.txt")

    assert result == {"ok": False, "error": "missing key 0 is too long to return"}


def test_generate_missing_loc_marks_paged_and_unresolved_results_partial(fake_mod_root, cache_dir):
    tool = _tool(fake_mod_root, cache_dir)

    result = tool(event_ids=["TestnsNews.42"], focus_ids=["missing"], limit=1)

    assert result["complete"] is False
    assert result["partial"] is True
    assert result["truncated"] is True
    assert result["unresolved"] == ["focus:missing"]


def test_generate_missing_loc_uses_event_referenced_keys_and_marks_missing_fields(
    fake_mod_root, cache_dir
):
    (fake_mod_root / "events" / "test_events.txt").write_text(
        "country_event = {\n"
        "\tid = Testns.8\n"
        "\ttitle = custom_event_title\n"
        "\toption = { name = custom_event_option }\n"
        "}\n",
        encoding="utf-8",
    )
    result = _tool(fake_mod_root, cache_dir)(event_ids=["Testns.8"])

    assert [entry["key"] for entry in result["loc_yml_keys"]] == [
        "custom_event_option",
        "custom_event_title",
    ]
    assert result["complete"] is False
    assert result["partial"] is True
    assert result["failures"] == ["event:Testns.8: desc localisation key is missing"]


def test_generate_missing_loc_collects_every_triggered_title_and_desc(fake_mod_root, cache_dir):
    (fake_mod_root / "events" / "triggered.txt").write_text(
        "country_event = {\n"
        "\tid = Testns.30\n"
        "\ttitle = { trigger = { has_war = yes } text = Testns.30.t0 }\n"
        "\ttitle = { trigger = { has_war = no } text = Testns.30.t1 }\n"
        "\tdesc = Testns.30.d\n"
        "\tdesc = { trigger = { has_war = yes } text = Testns.30.d_war }\n"
        '\tdesc = { trigger = { has_war = no } text = "[GetTestDesc]" }\n'
        "\toption = { name = Testns.30.a }\n"
        "}\n",
        encoding="utf-8",
    )
    result = _tool(fake_mod_root, cache_dir)(event_ids=["Testns.30"])

    assert [entry["key"] for entry in result["loc_yml_keys"]] == [
        "Testns.30.a",
        "Testns.30.d",
        "Testns.30.d_war",
        "Testns.30.t0",
        "Testns.30.t1",
    ]
    assert result["failures"] == []
    assert result["complete"] is True


def test_generate_missing_loc_reports_text_less_title_and_skips_hidden_fields(
    fake_mod_root, cache_dir
):
    (fake_mod_root / "events" / "odd_titles.txt").write_text(
        "country_event = {\n"
        "\tid = Testns.31\n"
        "\ttitle = { trigger = { has_war = yes } }\n"
        "\tdesc = Testns.31.d\n"
        "}\n"
        "country_event = {\n"
        "\tid = Testns.32\n"
        "\thidden = yes\n"
        "\toption = { name = Testns.32.a }\n"
        "}\n",
        encoding="utf-8",
    )
    result = _tool(fake_mod_root, cache_dir)(event_ids=["Testns.31", "Testns.32"])

    assert [entry["key"] for entry in result["loc_yml_keys"]] == ["Testns.31.d", "Testns.32.a"]
    assert result["failures"] == ["event:Testns.31: title has no scalar or text key"]
    assert result["partial"] is True


def test_generate_missing_loc_marks_structured_option_key_partial(fake_mod_root, cache_dir):
    (fake_mod_root / "events" / "structured_option.txt").write_text(
        "country_event = {\n"
        "  id = Testns.90\n"
        "  title = Testns.90.title\n"
        "  desc = Testns.90.desc\n"
        "  option = { name = { text = Testns.90.option } }\n"
        "}\n",
        encoding="utf-8",
    )
    result = _tool(fake_mod_root, cache_dir)(event_ids=["Testns.90"])
    assert result["complete"] is False
    assert result["partial"] is True
    assert any("option localisation key is non-scalar" in item for item in result["failures"])


@pytest.mark.parametrize("failure", ["missing", "parse"])
def test_generate_missing_loc_marks_unavailable_or_unreadable_event_source_partial(
    fake_mod_root, cache_dir, monkeypatch, failure
):
    from md_mcp.generators import missing_loc as module

    source = fake_mod_root / "events" / "broken.txt"
    source.write_text("broken", encoding="utf-8")
    monkeypatch.setattr(
        EventIndex,
        "resolve",
        lambda self, ident: {"file": "events/broken.txt", "line": 1},
    )
    if failure == "missing":
        monkeypatch.setattr(module, "resolve_scope_file", lambda *args: None)
    else:
        monkeypatch.setattr(module, "resolve_scope_file", lambda *args: source)
        monkeypatch.setattr(module, "parse_cached", lambda path: (_ for _ in ()).throw(OSError()))
    result = _tool(fake_mod_root, cache_dir)(event_ids=["Testns.91"])
    assert result["complete"] is False
    assert result["partial"] is True
    assert result["failures"]
