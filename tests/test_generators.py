"""Generator tests — every emitted block must round-trip through the parser."""

from __future__ import annotations

import contextlib
import json
import shutil

import pytest

from md_mcp.generators import (
    generate_decision,
    generate_event,
    generate_focus,
    generate_gfx_entry,
    generate_gfx_merge,
    generate_idea,
    generate_loc_stub,
)
from md_mcp.generators import gfx as gfx_mod
from md_mcp.indexes import GfxIndex
from md_mcp.indexes.localisation import _parse_loc_file
from md_mcp.paradox import parse_string
from md_mcp.paradox.nodes import symbol_or_str
from md_mcp.paradox.schema import (
    EVENT_KINDS,
    extract_decision_records,
    extract_event_records,
    extract_focus_records,
    extract_idea_records,
    extract_sprite_records,
    find_event_nodes,
)
from md_mcp.tools.resolver_tools import resolve_sprite_tool
from md_mcp.util.response import BUDGET_BYTES, mcp_result_size
from md_mcp.validators.runner import ValidatorRunner
from tests.support.real_mod import copy_tools


def test_focus_round_trips_and_extracts_correctly():
    r = generate_focus(
        id="TST_root",
        tag="TST",
        x=0,
        y=0,
        cost=10,
        completion_reward="add_political_power = 50",
    )
    # Wrap in focus_tree so the schema extractor sees it the way it would in-game.
    wrapped = "focus_tree = { id = test\n" + r["txt"] + "\n}"
    root = parse_string(wrapped)
    records = extract_focus_records(root, source=wrapped)
    assert any(rec["id"] == "TST_root" for rec in records)
    keys = {entry["key"] for entry in r["loc_yml_keys"]}
    assert keys == {"TST_root", "TST_root_desc"}


def test_focus_emits_prereq_and_mutex_correctly():
    r = generate_focus(
        id="TST_branch",
        tag="TST",
        x=1,
        y=1,
        relative_position_id="TST_root",
        prerequisites=[["TST_root"]],
        mutually_exclusive=["TST_other"],
    )
    wrapped = "focus_tree = { id = test\n" + r["txt"] + "\n}"
    root = parse_string(wrapped)
    [rec] = extract_focus_records(root)
    assert rec["prerequisites"] == [["TST_root"]]
    assert rec["mutually_exclusive"] == ["TST_other"]
    assert rec["relative_position_id"] == "TST_root"


def test_focus_defaults_to_tight_child_offset():
    r = generate_focus(id="TST_child", tag="TST", relative_position_id="TST_root")
    [rec] = extract_focus_records(parse_string("focus_tree = { id = test\n" + r["txt"] + "\n}"))
    assert (rec["x"], rec["y"]) == (0, 1)


def test_focus_logs_before_the_reward():
    r = generate_focus(id="TST_x", tag="TST", completion_reward="add_political_power = 50")
    assert (
        "\t\tcompletion_reward = {\n"
        '\t\t\tlog = "[GetDateText]: [Root.GetTag]: Focus TST_x"\n'
        "\t\t\tadd_political_power = 50\n"
        "\t\t}\n"
    ) in r["txt"]


@pytest.mark.parametrize("nothing", [None, "", "# TODO: pick a reward", "trigger = { a = b }"])
def test_no_log_without_an_effect_beside_it(nothing):
    scripts = [
        generate_focus(id="TST_x", tag="TST", completion_reward=nothing),
        generate_event(namespace="TST", number=1, options=[{"effects": nothing}]),
        generate_decision(id="TST_dec", complete_effect=nothing, remove_effect=nothing),
    ]

    for script in scripts:
        assert "log =" not in script["txt"]
        assert (nothing or "") in script["txt"]


def test_focus_filter_is_the_generic_one_unless_given():
    assert "search_filters = { FOCUS_FILTER_POLITICAL }" in generate_focus(id="A", tag="TST")["txt"]

    given = ["FOCUS_FILTER_ISRPOLIT", "FOCUS_FILTER_POLITICAL"]
    focus = generate_focus(id="ISR_a", tag="ISR", search_filters=given)["txt"]
    assert "search_filters = { FOCUS_FILTER_ISRPOLIT FOCUS_FILTER_POLITICAL }" in focus


def test_event_round_trips_with_options():
    r = generate_event(
        namespace="Test",
        number=1,
        options=[
            {"label": "Yes", "effects": "add_political_power = 25"},
            {"label": "No"},
        ],
    )
    root = parse_string(r["txt"])
    [rec] = extract_event_records(root)
    assert rec["id"] == "Test.1"
    assert rec["kind"] == "country_event"

    keys = {entry["key"] for entry in r["loc_yml_keys"]}
    assert keys == {"Test.1.t", "Test.1.d", "Test.1.a", "Test.1.b"}
    assert r["namespace_directive"] == "add_namespace = Test"


@pytest.mark.parametrize("kind", EVENT_KINDS)
def test_event_canonical_kinds_are_accepted(kind):
    result = generate_event(namespace="X", number=1, kind=kind)

    assert result["txt"].startswith(f"{kind} = {{")


@pytest.mark.parametrize(
    ("kind", "subject"),
    [
        ("country_event", "This.GetTag"),
        ("news_event", "This.GetTag"),
        ("state_event", "This.GetID"),
        ("unit_leader_event", "This.GetTag"),
        ("operative_leader_event", "This.GetName"),
    ],
)
def test_event_log_subject_matches_option_scope(kind, subject):
    result = generate_event(
        namespace="X", number=1, kind=kind, options=[{"effects": "custom_effect = yes"}]
    )

    assert f'log = "[GetDateText]: [{subject}]: X.1.a executed"' in result["txt"]


def test_event_invalid_kind_rejected():
    with pytest.raises(ValueError):
        generate_event(namespace="X", number=1, kind="bogus_event")


def test_event_default_output():
    result = generate_event(namespace="X", number=1)

    assert result["txt"] == (
        "country_event = {\n"
        "\tid = X.1\n"
        "\ttitle = X.1.t\n"
        "\tdesc = X.1.d\n"
        "\n"
        "\tis_triggered_only = yes\n"
        "\n"
        "\toption = {\n"
        "\t\tname = X.1.a\n"
        "\t}\n"
        "}"
    )


def test_event_keeps_its_trigger_when_only_a_script_fires_it():
    result = generate_event(namespace="X", number=1, trigger="has_war = no")

    assert "\tis_triggered_only = yes\n\n\ttrigger = {\n\t\thas_war = no\n\t}\n" in result["txt"]


def test_event_option_fields_are_all_used():
    option = {
        "name": "X.1.accept",
        "label": "Accept",
        "effects": "add_stability = 0.1",
        "ai_chance": 0.5,
    }
    result = generate_event(namespace="X", number=1, options=[option, {"ai_chance": "3"}])

    assert result["txt"].endswith(
        "\toption = {\n"
        "\t\tname = X.1.accept\n"
        '\t\tlog = "[GetDateText]: [This.GetTag]: X.1.accept executed"\n'
        "\t\tadd_stability = 0.1\n"
        "\t\tai_chance = { base = 0.5 }\n"
        "\t}\n"
        "\n"
        "\toption = {\n"
        "\t\tname = X.1.b\n"
        "\t\tai_chance = { base = 3 }\n"
        "\t}\n"
        "}"
    )
    assert result["loc_yml_keys"][2:] == [
        {"key": "X.1.accept", "value": "Accept"},
        {"key": "X.1.b", "value": "Continue"},
    ]


def test_event_too_many_options_rejected():
    with pytest.raises(ValueError):
        generate_event(namespace="X", number=1, options=[{}] * 27)


@pytest.mark.parametrize("ai_chance", ["bad", "nan", "1 }", True, float("inf")])
def test_event_invalid_ai_chance_rejected(ai_chance):
    with pytest.raises(ValueError, match=r"options\[1\]\.ai_chance must be a number"):
        generate_event(namespace="X", number=1, options=[{}, {"ai_chance": ai_chance}])


@pytest.mark.parametrize(
    ("generate", "arguments", "message"),
    [
        (generate_focus, {"id": "bad id", "tag": "TST"}, "id must be a plain identifier"),
        (generate_focus, {"id": "TST_a", "tag": "T{"}, "tag must be a plain identifier"),
        (
            generate_focus,
            {"id": "TST_a", "tag": "TST", "prerequisites": [["TST_b", "TST c"]]},
            "prerequisites must be a plain identifier",
        ),
        (generate_focus, {"id": "TST_a", "tag": "TST", "cost": -1}, "cost must not be negative"),
        (
            generate_focus,
            {"id": "TST_a", "tag": "TST", "completion_reward": "add_stability = { 0.1"},
            "completion_reward is not valid script",
        ),
        (
            generate_focus,
            {"id": "TST_a", "tag": "TST", "available": "always = yes }\nfoo = {"},
            "available is not valid script",
        ),
        (generate_event, {"namespace": "tst", "number": 0}, "number must be 1 or more"),
        (generate_event, {"namespace": "t s", "number": 1}, "namespace must be a plain"),
        (
            generate_event,
            {"namespace": "tst", "number": 1, "options": [{"effects": "a = { b"}]},
            "options[0].effects is not valid script",
        ),
        (
            generate_event,
            {"namespace": "tst", "number": 1, "options": [{"effects": ["a = b"]}]},
            "options[0].effects must be script text, got list",
        ),
        (
            generate_event,
            {"namespace": "tst", "number": 1, "options": [{"effect": "a = b", "trigger": ""}]},
            "options[0] does not take 'effect', 'trigger'. "
            "Its fields: name, label, ai_chance, effects",
        ),
        (
            generate_event,
            {"namespace": "tst", "number": 1, "options": [{"name": "not a key"}]},
            "options[0].name must be a plain identifier",
        ),
        (generate_decision, {"id": "TST dec"}, "id must be a plain identifier"),
        (generate_decision, {"id": "TST_dec", "icon": "bad icon"}, "icon must be one name"),
        (generate_decision, {"id": "TST_dec", "icon": "a cost = 5"}, "icon must be one name"),
        (generate_decision, {"id": "TST_dec", "icon": "a }"}, "icon is not valid script"),
        (
            generate_decision,
            {"id": "TST_dec", "complete_effect": "a = b = c"},
            "complete_effect is not valid script",
        ),
        (generate_idea, {"id": "TST_idea", "picture": "a b"}, "picture must be a plain"),
        (
            generate_idea,
            {"id": "TST_idea", "modifier": "stability_factor = { 0.1"},
            "modifier is not valid script",
        ),
        (
            generate_gfx_entry,
            {"name": "GFX_x", "texturefile": "x.dds", "kind": "bogus"},
            "Unsupported kind: bogus",
        ),
        (
            generate_gfx_entry,
            {"name": "GFX_x", "texturefile": "x.dds", "frames": 0},
            "frames must be 1 or more",
        ),
        (generate_gfx_entry, {"name": 'GFX"x', "texturefile": "x.dds"}, "name must be one line"),
        (generate_gfx_entry, {"name": "GFX_x", "texturefile": 'x".dds'}, "texturefile must be"),
        (generate_loc_stub, {"keys": [], "lang": "english"}, "lang must be a language header"),
        (generate_loc_stub, {"keys": [{"value": "x"}]}, "keys[0].key must be"),
        (generate_loc_stub, {"keys": [{"key": "a: b", "value": "x"}]}, "keys[0].key must be"),
        (generate_loc_stub, {"keys": [{"key": "a", "value": 3}]}, "keys[0].value must be"),
    ],
)
def test_generators_reject_input_that_would_emit_broken_script(generate, arguments, message):
    with pytest.raises(ValueError) as raised:
        generate(**arguments)

    assert message in str(raised.value)


def test_decision_icon_may_still_be_a_block():
    out = generate_decision(id="TST_dec", icon="{ key = GFX_a trigger = { always = yes } }")

    assert "icon = { key = GFX_a trigger = { always = yes } }" in out["txt"]


def test_empty_optional_ids_count_as_omitted():
    focus = generate_focus(id="TST_a", tag="TST", icon="", relative_position_id="")["txt"]
    assert "relative_position_id" not in focus and "GFX_placeholder_focus" in focus
    assert "allowed" not in generate_decision(id="TST_dec", tag="", icon="")["txt"]
    assert "allowed" not in generate_idea(id="TST_idea", tag="", picture="")["txt"]


def test_gfx_name_may_contain_spaces():
    out = generate_gfx_entry(name="Alexander Zakharchenko", texturefile="gfx/leaders/a.dds")

    assert 'name = "Alexander Zakharchenko"' in out["txt"]


def test_gfx_kind_is_case_insensitive():
    out = generate_gfx_entry(name="GFX_x", texturefile="x.dds", kind="SpriteType")

    assert out["txt"].startswith("\tSpriteType = {")


def test_simple_generators_bound_oversized_payloads():
    huge = "x" * 120_000
    results = [
        generate_focus(id="TST_x", tag="TST", x=0, y=0, completion_reward=huge),
        generate_event(namespace="TST", number=1, options=[{"effects": huge}]),
        generate_decision(id="TST_dec", complete_effect=huge),
        generate_idea(id="TST_idea", modifier=huge),
        generate_gfx_entry(name=huge, texturefile="gfx/test.dds"),
    ]

    for result in results:
        assert result["size_truncated"] is True
        assert result["txt_dropped"] > 0
        assert len(json.dumps(result, ensure_ascii=False).encode("utf-8")) <= BUDGET_BYTES


def test_decision_round_trips():
    r = generate_decision(id="TST_dec", tag="TST", cost=50, complete_effect="add_stability = 0.05")
    # Wrap in a category since the extractor requires that nesting.
    wrapped = "TST_cat = {\n" + r["txt"] + "\n}"
    root = parse_string(wrapped)
    records = extract_decision_records(root)
    assert [rec["id"] for rec in records] == ["TST_dec"]
    assert records[0]["category"] == "TST_cat"
    # `allowed = { original_tag = TAG }` is auto-built from the tag arg.
    assert "original_tag = TST" in r["txt"]


def test_idea_round_trips():
    r = generate_idea(id="TST_idea", tag="TST", modifier="stability_factor = 0.05")
    wrapped = "ideas = { country = {\n" + r["txt"] + "\n} }"
    root = parse_string(wrapped)
    records = extract_idea_records(root)
    assert [rec["id"] for rec in records] == ["TST_idea"]
    # The mod rejects `allowed` in a category without a slot, such as `country`.
    assert "allowed" not in r["txt"]


@pytest.mark.parametrize(
    ("generate", "arguments", "title"),
    [
        (generate_focus, {"id": "TST_new_road", "tag": "TST"}, "New Road"),
        (generate_focus, {"id": "new_road", "tag": "TST"}, "New Road"),
        (generate_decision, {"id": "TST_new_road", "tag": "tst"}, "New Road"),
        (generate_decision, {"id": "TST_new_road"}, "Tst New Road"),
        (generate_idea, {"id": "TST_new_road", "tag": "TST"}, "New Road"),
        (generate_idea, {"id": "TST_new_road", "tag": "TST", "title": "A Road"}, "A Road"),
    ],
)
def test_placeholder_title_leaves_out_the_country_tag(generate, arguments, title):
    assert generate(**arguments)["loc_yml_keys"][0]["value"] == title


def test_decision_icon_contract_is_verbatim():
    bare = generate_decision(id="TST_bare", icon="generic_construction")
    assert "\t\ticon = generic_construction" in bare["txt"]
    assert "GFX_decision_generic_construction" not in bare["txt"]

    full = generate_decision(id="TST_full", icon="GFX_decision_generic_form_nation")
    assert "\t\ticon = GFX_decision_generic_form_nation" in full["txt"]

    default = generate_decision(id="TST_none")
    assert "\t\ticon = generic_decision" in default["txt"]


def test_decision_blocks_render_exactly():
    r = generate_decision(
        id="TST_dec",
        state_target=True,
        target_root_trigger="always = yes",
        target_trigger="FROM = { always = yes }",
        visible="has_war = no",
        available="has_stability > 0.5\n\nhas_war = no",
        days_remove=30,
        cancel_trigger="has_war = yes",
        complete_effect="add_political_power = 50",
        remove_effect="add_stability = -0.05",
        ai_base=5,
    )
    assert r["txt"] == "\n".join(
        [
            "\tTST_dec = {",
            "\t\ticon = generic_decision",
            "",
            "\t\tstate_target = yes",
            "\t\ttarget_root_trigger = {",
            "\t\t\talways = yes",
            "\t\t}",
            "\t\ttarget_trigger = {",
            "\t\t\tFROM = { always = yes }",
            "\t\t}",
            "",
            "\t\tvisible = {",
            "\t\t\thas_war = no",
            "\t\t}",
            "",
            "\t\tavailable = {",
            "\t\t\thas_stability > 0.5",
            "",
            "\t\t\thas_war = no",
            "\t\t}",
            "",
            "\t\tcost = 25",
            "\t\tdays_remove = 30",
            "",
            "\t\tcancel_trigger = {",
            "\t\t\thas_war = yes",
            "\t\t}",
            "",
            "\t\tcomplete_effect = {",
            '\t\t\tlog = "[GetDateText]: [Root.GetTag]: Decision TST_dec completed"',
            "\t\t\tadd_political_power = 50",
            "\t\t}",
            "",
            "\t\tremove_effect = {",
            '\t\t\tlog = "[GetDateText]: [Root.GetTag]: Decision TST_dec removed"',
            "\t\t\tadd_stability = -0.05",
            "\t\t}",
            "",
            "\t\tai_will_do = {",
            "\t\t\tbase = 5",
            "\t\t}",
            "\t}",
        ]
    )


def test_idea_picture_contract_is_verbatim():
    bare = generate_idea(id="TST_bare", picture="international_treaty2")
    assert "\t\t\tpicture = international_treaty2" in bare["txt"]
    assert "picture = GFX_idea_international_treaty2" not in bare["txt"]

    full = generate_idea(id="TST_full", picture="GFX_idea_x")
    assert "\t\t\tpicture = GFX_idea_x" in full["txt"]
    assert "\t\t\tpicture = x\n" not in full["txt"]

    default = generate_idea(id="TST_none")
    assert "\t\t\tpicture = WIP_idea" in default["txt"]


def test_idea_blocks_render_exactly():
    r = generate_idea(
        id="TST_idea",
        available="has_war = no",
        cancel="has_war = yes",
        cost=150,
        modifier="stability_factor = 0.05",
        research_bonus="land_doctrine = 0.05",
        equipment_bonus="infantry_equipment = { build_cost_ic = -0.1 }",
        targeted_modifier="tag = GER\nattack_bonus_against = 0.1",
    )
    assert r["txt"] == "\n".join(
        [
            "\t\tTST_idea = {",
            "\t\t\tpicture = WIP_idea",
            "\t\t\tavailable = {",
            "\t\t\t\thas_war = no",
            "\t\t\t}",
            "\t\t\tcancel = {",
            "\t\t\t\thas_war = yes",
            "\t\t\t}",
            "\t\t\tcost = 150",
            "\t\t\tmodifier = {",
            "\t\t\t\tstability_factor = 0.05",
            "\t\t\t}",
            "\t\t\tresearch_bonus = {",
            "\t\t\t\tland_doctrine = 0.05",
            "\t\t\t}",
            "\t\t\tequipment_bonus = {",
            "\t\t\t\tinfantry_equipment = { build_cost_ic = -0.1 }",
            "\t\t\t}",
            "\t\t\ttargeted_modifier = {",
            "\t\t\t\ttag = GER",
            "\t\t\t\tattack_bonus_against = 0.1",
            "\t\t\t}",
            "\t\t}",
        ]
    )


def test_optional_arguments_each_emit_their_line():
    decision = generate_decision(id="TST_dec", allowed="has_war = no", days_re_enable=14)["txt"]
    assert "\t\tallowed = {\n\t\t\thas_war = no\n\t\t}" in decision
    assert "\t\tdays_re_enable = 14" in decision

    idea = generate_idea(id="TST_idea", allowed="has_war = no", removal_cost=10)["txt"]
    assert "\t\t\tallowed = {\n\t\t\t\thas_war = no\n\t\t\t}" in idea
    assert "\t\t\tremoval_cost = 10" in idea

    event = generate_event(
        namespace="X", number=1, fire_only_once=True, options=[{"ai_chance": "3"}]
    )["txt"]
    assert "\tfire_only_once = yes" in event
    assert "\t\tai_chance = { base = 3 }" in event


def test_event_and_focus_blocks_render_exactly():
    event = generate_event(
        namespace="tst",
        number=1,
        is_triggered_only=False,
        trigger="has_war = no",
        immediate="add_stability = 0.01",
    )
    assert (
        "\n\ttrigger = {\n\t\thas_war = no\n\t}\n"
        "\n\timmediate = {\n\t\tadd_stability = 0.01\n\t}\n"
        "\n\toption = {\n"
    ) in event["txt"]

    focus = generate_focus(id="TST_f", tag="TST", available="has_war = no")
    assert ("\n\t\tavailable = {\n\t\t\thas_war = no\n\t\t}\n\n\t\tai_will_do = {\n") in focus[
        "txt"
    ]


@pytest.mark.parametrize(
    ("icon", "emitted"),
    [
        (None, "GFX_placeholder_focus"),
        ("", "GFX_placeholder_focus"),
        ("focus_custom", "GFX_focus_custom"),
        ("GFX_focus_custom", "GFX_focus_custom"),
        ("gfx_focus_custom", "GFX_gfx_focus_custom"),
    ],
)
def test_focus_icon_keeps_full_gfx_id_and_prefixes_bare_suffix(icon, emitted):
    r = generate_focus(id="TST_x", tag="TST", x=0, y=0, icon=icon)

    assert f"\t\ticon = {emitted}" in r["txt"].splitlines()


@pytest.mark.parametrize("picture", [None, ""])
@pytest.mark.parametrize("kind", EVENT_KINDS)
def test_only_news_events_need_a_default_picture(kind, picture):
    result = generate_event(namespace="TST", number=1, kind=kind, picture=picture)

    [node] = find_event_nodes(parse_string(result["txt"]), "TST.1")
    expected = "GFX_news_press_conference" if kind == "news_event" else None
    assert symbol_or_str(node.get("picture")) == expected


@pytest.mark.parametrize(
    ("picture", "emitted"),
    [
        ("event_custom", "GFX_event_custom"),
        ("GFX_event_custom", "GFX_event_custom"),
        ("gfx_event_custom", "GFX_gfx_event_custom"),
    ],
)
@pytest.mark.parametrize("kind", ["country_event", "news_event"])
def test_event_picture_keeps_full_gfx_id_and_prefixes_bare_suffix(kind, picture, emitted):
    r = generate_event(namespace="TST", number=1, kind=kind, picture=picture)

    assert f"\tpicture = {emitted}" in r["txt"].splitlines()


def test_resolved_sprite_name_round_trips_through_focus_and_event(fake_mod_root, cache_dir):
    index = GfxIndex(fake_mod_root, cache_dir, None)
    resolved = resolve_sprite_tool("GFX_test_sprite_one", index)["name"]
    focus = generate_focus(id="TST_x", tag="TST", x=0, y=0, icon=resolved)
    event = generate_event(namespace="TST", number=1, picture=resolved)

    [focus_rec] = extract_focus_records(
        parse_string("focus_tree = { id = test\n" + focus["txt"] + "\n}")
    )
    [event_node] = find_event_nodes(parse_string(event["txt"]), "TST.1")

    assert resolved == "GFX_test_sprite_one"
    assert focus_rec["icon"] == resolved
    assert symbol_or_str(event_node.get("picture")) == resolved


def test_gfx_round_trips():
    r = generate_gfx_entry(name="GFX_test", texturefile="gfx/test.dds", frames=4)
    wrapped = "spriteTypes = {\n" + r["txt"] + "\n}"
    root = parse_string(wrapped)
    [rec] = extract_sprite_records(root)
    assert rec["name"] == "GFX_test"
    assert rec["texturefile"] == "gfx/test.dds"
    assert "\t\tnoOfFrames = 4" in r["txt"]
    assert "legacyLazyLoad" not in r["txt"]

    lazy = generate_gfx_entry(name="GFX_lazy", texturefile="gfx/lazy.dds", legacy_lazy_load=True)
    assert "\t\tlegacyLazyLoad = yes" in lazy["txt"]


def test_loc_stub_bom_and_escaping():
    r = generate_loc_stub(
        [
            {"key": "K1", "value": "Simple"},
            {"key": "K2", "value": 'has "quotes" and a \\ backslash'},
        ],
        bom_prefix=True,
    )
    assert r["txt"].startswith("﻿")
    assert "l_english:" in r["txt"]
    assert r"\"" in r["txt"]
    assert r["txt"].encode("utf-8").startswith(b"\xef\xbb\xbf")
    assert set(r) == {"ok", "txt"}


def test_loc_stub_returns_the_keys_that_fit_and_says_how_to_get_the_rest():
    keys = [{"key": f"TST_key_{i}", "value": 'A "quoted" value'} for i in range(3000)]
    expected = "l_english:\n" + "".join(
        f' {entry["key"]}: "A \\"quoted\\" value"\n' for entry in keys
    )

    txt, calls, rest = "", 0, keys
    while rest:
        page = generate_loc_stub(rest, include_header=not calls)
        assert mcp_result_size(page) <= BUDGET_BYTES
        count = page.get("returned", len(rest))
        assert ("truncated" in page) is (count < len(rest))
        txt += page["txt"]
        rest, calls = rest[count:], calls + 1

    assert calls > 1
    assert txt == expected


def test_loc_stub_refuses_a_value_no_response_can_hold():
    with pytest.raises(ValueError, match=r"keys\[0\]\.value is too long"):
        generate_loc_stub([{"key": "K", "value": "x" * 120_000}])


def test_loc_stub_append_mode_skips_header():
    r = generate_loc_stub([{"key": "K", "value": "V"}], include_header=False)
    assert "l_english:" not in r["txt"]
    assert ' K: "V"' in r["txt"]


@pytest.mark.parametrize(
    ("value", "escaped"),
    [
        pytest.param("First\nSecond", r"First\nSecond", id="lf"),
        pytest.param("First\r\nSecond", r"First\nSecond", id="crlf"),
        pytest.param("First\rSecond", r"First\nSecond", id="cr"),
        pytest.param("First\vSecond", r"First\nSecond", id="vt"),
        pytest.param("First\fSecond", r"First\nSecond", id="ff"),
        pytest.param("First\x1cSecond", r"First\nSecond", id="file-separator"),
        pytest.param("First\x1dSecond", r"First\nSecond", id="group-separator"),
        pytest.param("First\x1eSecond", r"First\nSecond", id="record-separator"),
        pytest.param("First\x85Second", r"First\nSecond", id="next-line"),
        pytest.param("First\u2028Second", r"First\nSecond", id="line-separator"),
        pytest.param("First\u2029Second", r"First\nSecond", id="paragraph-separator"),
        pytest.param("A\n\nB", r"A\n\nB", id="two-lf"),
        pytest.param("A\r\n\r\nB", r"A\n\nB", id="two-crlf"),
        pytest.param('say "hi"\nbye', r"say \"hi\"\nbye", id="quote-before-break"),
        pytest.param('hi\n"bye"', r"hi\n\"bye\"", id="quote-after-break"),
        pytest.param("a\\\nb", r"a\\\nb", id="backslash-before-break"),
        pytest.param("a\n\\b", r"a\n\\b", id="backslash-after-break"),
        pytest.param("a\\nb", r"a\\nb", id="literal-backslash-n-stays-doubled"),
    ],
)
def test_loc_stub_escapes_line_breaks(value, escaped):
    r = generate_loc_stub([{"key": "K", "value": value}], include_header=False)
    assert r["txt"] == f' K: "{escaped}"\n'


@pytest.mark.parametrize("bom_prefix", [False, True])
@pytest.mark.parametrize("include_header", [True, False])
@pytest.mark.parametrize(
    ("value", "parsed"),
    [
        pytest.param("First\nSecond", "First\nSecond", id="lf"),
        pytest.param("First\r\nSecond", "First\nSecond", id="crlf"),
        pytest.param("First\rSecond", "First\nSecond", id="cr"),
        pytest.param("First\vSecond", "First\nSecond", id="vt"),
        pytest.param("First\fSecond", "First\nSecond", id="ff"),
        pytest.param("First\x1cSecond", "First\nSecond", id="file-separator"),
        pytest.param("First\x1dSecond", "First\nSecond", id="group-separator"),
        pytest.param("First\x1eSecond", "First\nSecond", id="record-separator"),
        pytest.param("First\x85Second", "First\nSecond", id="next-line"),
        pytest.param("First\u2028Second", "First\nSecond", id="line-separator"),
        pytest.param("First\u2029Second", "First\nSecond", id="paragraph-separator"),
        pytest.param('say "hi"\nbye', 'say "hi"\nbye', id="quote-before-break"),
        pytest.param('"First\nSecond"', '"First\nSecond"', id="break-between-quotes"),
        pytest.param(r"a\nb", r"a\nb", id="literal-backslash-n"),
    ],
)
def test_loc_stub_line_breaks_round_trip(value, parsed, include_header, bom_prefix):
    r = generate_loc_stub(
        [{"key": "TST_desc", "value": value}, {"key": "TST_next", "value": "tail"}],
        include_header=include_header,
        bom_prefix=bom_prefix,
    )
    keys = _parse_loc_file(r["txt"], "test_l_english.yml")["keys"]
    assert [(k["key"], k["value"]) for k in keys] == [("TST_desc", parsed), ("TST_next", "tail")]


def test_loc_parser_distinguishes_newline_from_escaped_backslash_n():
    content = 'l_english:\n literal: "\\\\n"\n newline: "\\n"\n'

    parsed = _parse_loc_file(content, "test_l_english.yml")

    assert [(entry["key"], entry["value"]) for entry in parsed["keys"]] == [
        ("literal", r"\n"),
        ("newline", "\n"),
    ]


def _render(name: str, tex: str) -> str:
    return f'\tspriteType = {{\n\t\tname = "{name}"\n\t\ttexturefile = "{tex}"\n\t}}\n'


def test_merge_appends_new_and_keeps_unchanged():
    original = "spriteTypes = {\n" + _render("GFX_a", "gfx/a.dds") + "}\n"
    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds", "GFX_b": "gfx/b.dds"}, _render)
    assert out["new"] == ["GFX_b"]
    assert out["changed"] == []
    assert out["orphaned"] == []
    assert out["would_write"] is True
    assert 'name = "GFX_a"' in out["txt"]
    assert 'name = "GFX_b"' in out["txt"]
    assert original.split("GFX_a")[0] in out["txt"]


def test_merge_replaces_changed_texture_in_place():
    original = "spriteTypes = {\n" + _render("GFX_a", "gfx/old.dds") + "}\n"
    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/new.dds"}, _render)
    assert out["changed"] == [("GFX_a", "gfx/old.dds")]
    assert out["new"] == []
    assert "gfx/new.dds" in out["txt"]
    assert "gfx/old.dds" not in out["txt"]
    assert "\tspriteType" in out["txt"]


def test_merge_reports_orphans_and_does_not_delete_them():
    original = (
        "spriteTypes = {\n"
        + _render("GFX_keep", "gfx/keep.dds")
        + _render("GFX_gone", "gfx/gone.dds")
        + "}\n"
    )
    out = gfx_mod.merge_gfx_text(original, {"GFX_keep": "gfx/keep.dds"}, _render)
    assert out["orphaned"] == ["GFX_gone"]
    assert 'name = "GFX_gone"' in out["txt"]
    assert out["would_write"] is False


def test_merge_dedup_same_texture():
    original = (
        "spriteTypes = {\n"
        + _render("GFX_a", "gfx/a.dds")
        + _render("GFX_a", "gfx/a.dds")
        + _render("GFX_b", "gfx/b.dds")
        + "}\n"
    )
    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds", "GFX_b": "gfx/b.dds"}, _render)
    assert out["deduped"] == ["GFX_a"]
    assert out["conflicts"] == []
    assert out["txt"].count('name = "GFX_a"') == 1
    assert out["would_write"] is True


def test_merge_dedup_same_line_does_not_remove_neighboring_blocks():
    original = (
        'spriteTypes = { spriteType = { name = "GFX_a" texturefile = "gfx/a.dds" } '
        'spriteType = { name = "GFX_a" texturefile = "gfx/a.dds" } '
        'spriteType = { name = "GFX_b" texturefile = "gfx/b.dds" } }'
    )

    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds", "GFX_b": "gfx/b.dds"}, _render)

    assert out["deduped"] == ["GFX_a"]
    assert out["txt"].count('name = "GFX_a"') == 1
    assert out["txt"].count('name = "GFX_b"') == 1
    assert out["txt"].startswith("spriteTypes = {")
    assert out["txt"].rstrip().endswith("}")


def test_merge_scanner_ignores_comments_and_string_braces():
    original = (
        'spriteTypes = { # spriteType = { name = "GFX_fake" }\n'
        '  note = "brace } and spriteType = { name = \\"GFX_fake2\\" }"\n'
        + _render("GFX_a", "gfx/a.dds")
        + "}\n"
    )

    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds"}, _render)

    assert out["deduped"] == []
    assert out["orphaned"] == []
    assert 'name = "GFX_a"' in out["txt"]
    assert out["txt"].count('name = "GFX_fake"') == 1  # comment is preserved, not parsed


def test_merge_metadata_ignores_commented_assignments():
    original = (
        "spriteTypes = {\n"
        "  spriteType = {\n"
        '    # name = "GFX_fake" texturefile = "gfx/fake.dds"\n'
        '    label = "name = \\"GFX_other\\" texturefile = \\"gfx/other.dds\\""\n'
        '    name = "GFX_real"\n'
        '    texturefile = "gfx/old.dds"\n'
        "  }\n}\n"
    )

    out = gfx_mod.merge_gfx_text(original, {"GFX_real": "gfx/new.dds"}, _render)

    assert out["changed"] == [("GFX_real", "gfx/old.dds")]
    assert out["orphaned"] == []
    assert "gfx/new.dds" in out["txt"]
    assert "GFX_fake" not in out["orphaned"]


def test_merge_appends_before_structural_root_brace_not_comment_brace():
    original = "spriteTypes = {\n" + _render("GFX_a", "gfx/a.dds") + "} # }\n"

    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds", "GFX_b": "gfx/b.dds"}, _render)

    assert out["txt"].count("spriteType = {") == 2
    assert out["txt"].rstrip().endswith("} # }")
    assert out["txt"].count("}\n") >= 2


def test_merge_appends_inside_lowercase_spritetypes_root_staying_parseable_and_idempotent():
    """Append inside a lowercase root and keep repeated merges unchanged."""
    original = "spritetypes = {\n" + _render("GFX_a", "gfx/a.dds") + "}\n"
    entries = {"GFX_a": "gfx/a.dds", "GFX_b": "gfx/b.dds"}

    out = gfx_mod.merge_gfx_text(original, entries, _render)

    from md_mcp.paradox import parse_string

    tree = parse_string(out["txt"])
    top = tree.children()
    assert len(top) == 1

    types_block = top[0]
    sprite_blocks = [child for child in types_block.children() if child.name == "spriteType"]
    assert len(sprite_blocks) == 2

    again = gfx_mod.merge_gfx_text(out["txt"], entries, _render)
    assert again["txt"] == out["txt"]
    assert again["would_write"] is False


def test_merge_dedup_divergent_texture_is_reported():
    original = (
        "spriteTypes = {\n" + _render("GFX_a", "gfx/a.dds") + _render("GFX_a", "gfx/a2.dds") + "}\n"
    )
    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds"}, _render)
    assert out["deduped"] == ["GFX_a"]
    assert out["conflicts"] == [{"name": "GFX_a", "kept": "gfx/a.dds", "dropped": "gfx/a2.dds"}]
    assert out["txt"].count('name = "GFX_a"') == 1
    assert "gfx/a2.dds" not in out["txt"]


def test_merge_dedup_removes_trailing_inline_comment():
    dup = (
        "\tspriteType = {\n"
        '\t\tname = "GFX_a"\n'
        '\t\ttexturefile = "gfx/a.dds"\n'
        "\t} # duplicate, remove me\n"
    )
    original = "spriteTypes = {\n" + _render("GFX_a", "gfx/a.dds") + dup + "}\n"
    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds"}, _render)
    assert "remove me" not in out["txt"]
    assert out["txt"].count('name = "GFX_a"') == 1


def test_merge_dedup_of_last_block_keeps_closing_brace():
    original = (
        "spriteTypes = {\n"
        + _render("GFX_b", "gfx/b.dds")
        + _render("GFX_a", "gfx/a.dds")
        + _render("GFX_a", "gfx/a.dds")
        + "}\n"
    )
    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds", "GFX_b": "gfx/b.dds"}, _render)
    assert out["txt"].count('name = "GFX_a"') == 1
    assert out["txt"].rstrip().endswith("}")


def test_merge_protected_name_is_not_updated():
    original = "spriteTypes = {\n" + _render("GFX_keep", "gfx/old.dds") + "}\n"
    out = gfx_mod.merge_gfx_text(
        original,
        {"GFX_keep": "gfx/new.dds"},
        _render,
        protected=frozenset({"GFX_keep"}),
    )
    assert out["changed"] == []
    assert "gfx/old.dds" in out["txt"]
    assert out["would_write"] is False


def test_merge_is_idempotent():
    original = (
        "spriteTypes = {\n" + _render("GFX_a", "gfx/a.dds") + _render("GFX_a", "gfx/a.dds") + "}\n"
    )
    entries = {"GFX_a": "gfx/a.dds"}
    first = gfx_mod.merge_gfx_text(original, entries, _render)
    second = gfx_mod.merge_gfx_text(first["txt"], entries, _render)
    assert second["deduped"] == []
    assert second["would_write"] is False
    assert second["txt"] == first["txt"]


_A = _render("GFX_a", "gfx/a.dds")


@pytest.mark.parametrize(
    ("head", "tail", "new"),
    [
        pytest.param(
            'spriteTypes = {\n\tspriteType = {\n\t\ttexturefile = "gfx/x.dds"\n\t}\n' + _A,
            "}\n",
            ["GFX_b"],
            id="unnamed-block-is-not-an-entry",
        ),
        pytest.param(
            "# spriteTypes = { fake }\nspriteTypes = {\n" + _A,
            "}\n",
            ["GFX_b"],
            id="root-in-comment",
        ),
        pytest.param(
            'note = "spriteTypes = { fake }"\nspriteTypes = {\n' + _A,
            "}\n",
            ["GFX_b"],
            id="root-in-string",
        ),
        pytest.param("spriteTypes = {\n" + _A, "}\n# end", ["GFX_b"], id="comment-on-last-line"),
        pytest.param(
            'spriteTypes = {\n\tnote = "say \\"hi\\""\n\tpath = "ends in a backslash\\\\"\n' + _A,
            "}\n",
            ["GFX_b"],
            id="escaped-quote-and-backslash",
        ),
        pytest.param(
            '# a "stray quote in a comment\nspriteTypes = {\n' + _A,
            '} # and "another\n',
            ["GFX_b"],
            id="quotes-in-comments",
        ),
        pytest.param(
            'spriteTypes = {\n\tnote = "line one\n\tline two"\n' + _A,
            "}\n",
            ["GFX_b"],
            id="closed-multiline-string",
        ),
    ],
)
def test_merge_places_new_entries(head, tail, new):
    """New blocks go before the root's closing brace."""
    entries = {"GFX_a": "gfx/a.dds", "GFX_b": "gfx/b.dds"}

    out = gfx_mod.merge_gfx_text(head + tail, entries, _render)

    assert out["new"] == new
    assert out["txt"] == head + "".join(_render(n, entries[n]) for n in new) + tail
    assert out["orphaned"] == []


@pytest.mark.parametrize(
    "original",
    [
        'spriteType = { name = "GFX_a" texturefile = "gfx/a.dds" }\n',
        "spriteTypes = {\n" + _A,
        "# no sprites yet",
        'spriteType = { name = "GFX_z" texturefile = "gfx/z.dds" } # last',
        'note = "spriteTypes = { fake }"\n' + _A,
    ],
    ids=[
        "no-root",
        "root-never-closed",
        "comment-only",
        "block-then-comment",
        "one-line-string-mentions-root",
    ],
)
def test_merge_refuses_document_without_closed_root(original):
    with pytest.raises(ValueError, match=r"^gfx_file has no spriteTypes block$"):
        gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds", "GFX_b": "gfx/b.dds"}, _render)


def test_merge_refuses_unclosed_root_with_nothing_to_append():
    original = 'spriteTypes = {\n\tspriteType = {\n\t\tname = "GFX_a" # never closed'

    with pytest.raises(ValueError, match=r"^gfx_file has no spriteTypes block$"):
        gfx_mod.merge_gfx_text(original, {}, _render)


@pytest.mark.parametrize(
    ("original", "error"),
    [
        pytest.param(
            'note = "never closed\nspriteTypes = {\n' + _A + "}\n",
            "gfx_file has an unterminated string at line 1",
            id="unterminated-string-hides-everything",
        ),
        pytest.param(
            "spriteTypes = {\n" + _A + '}\nnote = "never closed\n',
            "gfx_file has an unterminated string at line 7",
            id="unterminated-after-closed-root",
        ),
        pytest.param(
            'note = "never closed',
            "gfx_file has an unterminated string at line 1",
            id="unterminated-without-root",
        ),
        pytest.param(
            "spriteTypes = {\n" + _A + '}\nnote = "abc\\',
            "gfx_file has an unterminated string at line 7",
            id="terminal-backslash",
        ),
        pytest.param(
            "spriteTypes = {\n" + _A + '}\nnote = "abc\\"',
            "gfx_file has an unterminated string at line 7",
            id="escaped-quote-at-eof",
        ),
        pytest.param(
            'spriteTypes = {\n\tnote = "oops\n\tlabel = "\n}\nother = "never closed\n',
            "gfx_file has an unterminated string at line 2",
            id="stray-quote-inside-root-that-still-closes",
        ),
        pytest.param(
            '# one\r\n# two\r\nnote = "never closed\r\nspriteTypes = {\r\n'
            + _A.replace("\n", "\r\n")
            + "}\r\n",
            "gfx_file has an unterminated string at line 3",
            id="crlf-line-count",
        ),
        pytest.param(
            'a = "x\nspriteTypes = {\n' + _A + 'b = "y\n}\n',
            "gfx_file has a multi-line string that hides a sprite block at line 1",
            id="two-quotes-hide-the-root",
        ),
        pytest.param(
            'spriteTypes = {\n\tnote = "oops\n' + _A + '\tother = "x\n}\n',
            "gfx_file has a multi-line string that hides a sprite block at line 2",
            id="two-quotes-hide-a-block-in-a-closed-root",
        ),
        pytest.param(
            'spriteTypes = {\n\tnote = "valid\n\tmulti-line"\n'
            + _A
            + '\toops = "x\n'
            + _render("GFX_c", "gfx/c.dds")
            + '\tend = "y\n}\n',
            "gfx_file has a multi-line string that hides a sprite block at line 8",
            id="hidden-block-line-is-the-hiding-string-not-an-earlier-multiline-one",
        ),
    ],
)
def test_merge_refuses_a_document_with_stray_quotes(original, error):
    with pytest.raises(ValueError) as raised:
        gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds", "GFX_b": "gfx/b.dds"}, _render)

    assert str(raised.value) == error


def test_merge_refuses_a_ten_megabyte_open_string():
    original = "spriteTypes = {\n" + _A + '}\nnote = "' + "a" * 10_000_000

    with pytest.raises(ValueError, match=r"^gfx_file has an unterminated string at line 7$"):
        gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds"}, _render)


def test_merge_refuses_a_megabyte_escape_dense_open_string():
    original = "spriteTypes = {\n" + _A + '}\nnote = "' + "\\a" * 500_000

    with pytest.raises(ValueError, match=r"^gfx_file has an unterminated string at line 7$"):
        gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds"}, _render)


_DENSE = "\\a" * 500_000


def test_merge_scans_flat_memory_through_dense_strings():
    """No per-iteration regex state: traced peak stays a few times the input."""
    import tracemalloc

    open_doc = "spriteTypes = {\n" + _A + '}\nnote = "' + _DENSE
    closed_doc = (
        "spriteTypes = {\n"
        + _render("GFX_a", "gfx/a.dds")
        + '\ttexturefile = "'
        + _DENSE
        + '"\n}\n'
    )

    for doc in (open_doc, closed_doc):
        tracemalloc.start()
        with contextlib.suppress(ValueError):
            gfx_mod.merge_gfx_text(doc, {"GFX_a": "gfx/a.dds"}, _render)
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert peak < 8 * len(doc), (peak, len(doc))


@pytest.mark.parametrize(
    ("note", "merges"),
    [
        pytest.param('"\\a\\"', False, id="escaped-quote-keeps-string-open"),
        pytest.param('"\\a\\\\"', True, id="double-backslash-closes"),
        pytest.param('"\\a\\\\\\"', False, id="triple-backslash-keeps-open"),
        pytest.param('"\\a\\\\\\\\"', True, id="quadruple-backslash-closes"),
        pytest.param('"\\a", "\\a\\" "\\a"', False, id="pairing-flips-with-escaped-quote"),
    ],
)
def test_merge_dense_backslash_parity_before_quotes(note, merges):
    """Backslash parity rules inside dense strings match the old pairing."""
    original = "spriteTypes = {\n" + _A + "}\nnote = " + note

    if merges:
        out = gfx_mod.merge_gfx_text(original, {"GFX_b": "gfx/b.dds"}, _render)
        assert out["new"] == ["GFX_b"]
    else:
        with pytest.raises(ValueError, match=r"^gfx_file has an unterminated string at line 7$"):
            gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds"}, _render)


def test_merge_parses_all_patterns_around_a_dense_closed_value():
    """Name/texturefile/brace/append scans all resume correctly after dense strings."""
    dense_value = ("\\a\n" * 500)[:-1]
    original = (
        "spriteTypes = {\n"
        + _render("GFX_a", "gfx/a.dds")
        + '\tspriteType = {\n\t\tname = "GFX_b"\n\t\ttexturefile = "'
        + dense_value
        + '"\n\t}\n'
        + '# trailing quote in comment: "\n'
        + "}\n"
    )
    entries = {"GFX_a": "gfx/new.dds", "GFX_c": "gfx/c.dds"}

    out = gfx_mod.merge_gfx_text(original, entries, _render)

    assert out["changed"] == [("GFX_a", "gfx/a.dds")]
    assert out["new"] == ["GFX_c"]
    assert [name for name, _tex, _start, _end in gfx_mod._parse_named_blocks(original)] == [
        "GFX_a",
        "GFX_b",
    ]
    assert out["orphaned"] == ["GFX_b"]
    assert out["txt"].count("spriteType = {") == 3
    again = gfx_mod.merge_gfx_text(out["txt"], entries, _render)
    assert again["txt"] == out["txt"]
    assert again["would_write"] is False


def test_merge_keeps_valid_dense_multiline_strings_and_comments_unchanged():
    original = (
        '# comment with a stray quote: "\n'
        "spriteTypes = {\n"
        + _render("GFX_a", "gfx/a.dds")
        + '\tnote = "'
        + "\\a\n\\a" * 1000
        + '"\n'
        + '\tpath = "ends with escaped backslash\\\\"\n'
        + "}\n"
    )

    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds"}, _render)

    assert out["txt"] == original
    assert out["would_write"] is False


def test_merge_stray_dense_quotes_still_hide_a_block():
    original = 'spriteTypes = {\n\tnote = "\n' + "\\a\n" * 1000 + _A + '\tother = "\n}\n'

    with pytest.raises(
        ValueError,
        match=r"^gfx_file has a multi-line string that hides a sprite block at line 2$",
    ):
        gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds"}, _render)


def test_merge_leaves_valid_strings_and_comments_unchanged():
    original = (
        '# a "stray quote in a comment\n'
        "spriteTypes = {\n"
        '\tnote = "say \\"hi\\""\n'
        '\tpath = "ends in a backslash\\\\"\n'
        '\ttext = "line one\n\tline two"\n' + _A + '} # and "another\n'
    )

    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/a.dds"}, _render)

    assert out["txt"] == original
    assert out["would_write"] is False
    assert out["new"] == []


def test_merge_appends_inside_the_root_when_a_replaced_block_breaks_quoting():
    original = "spriteTypes = {\n" + _A + "}\n"
    entries = {"GFX_a": 'gfx/"a.dds', "GFX_b": "gfx/b.dds"}

    out = gfx_mod.merge_gfx_text(original, entries, _render)

    assert out["changed"] == [("GFX_a", "gfx/a.dds")]
    assert out["new"] == ["GFX_b"]
    assert out["txt"].endswith(_render("GFX_b", "gfx/b.dds") + "}\n")


def test_merge_treats_whitespace_only_as_no_document():
    out = gfx_mod.merge_gfx_text(" \n\t", {"GFX_a": "gfx/a.dds"}, _render)

    assert out["new"] == ["GFX_a"]
    assert out["txt"] == "spriteTypes = {\n" + _A + "}\n"


def test_merge_skips_a_sprite_block_that_never_closes():
    original = 'spriteTypes = {\n}\nspriteType = {\n\tname = "GFX_a" # never closed'

    out = gfx_mod.merge_gfx_text(original, {}, _render)

    assert out["txt"] == original
    assert out["orphaned"] == []
    assert out["would_write"] is False


def test_merge_matches_keys_as_whole_words():
    original = (
        "spriteTypes = {\n"
        "\tcorneredTileSpriteType = {\n"
        '\t\tname = "GFX_tile"\n'
        '\t\ttexturefile = "gfx/tile.dds"\n'
        "\t}\n"
        "\tspriteType = {\n"
        '\t\tsprite_name = "GFX_other"\n'
        '\t\tname = "GFX_a"\n'
        '\t\tmy_texturefile = "gfx/other.dds"\n'
        '\t\ttexturefile = "gfx/old.dds"\n'
        "\t}\n"
        "}\n"
    )

    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/new.dds"}, _render)

    assert out["changed"] == [("GFX_a", "gfx/old.dds")]
    assert out["orphaned"] == ["GFX_tile"]
    assert 'name = "GFX_tile"' in out["txt"]


def test_merge_reads_values_without_quotes():
    original = (
        "spriteTypes = {\n"
        "\tspriteType = {\n\t\tname = GFX_a # a comment\n\t\ttextureFile = gfx/a.dds\n\t}\n"
        "\tspritetype = { Name = GFX_b texturefile = gfx/old.dds }\n"
        "}\n"
    )
    entries = {"GFX_a": "gfx/a.dds", "GFX_b": "gfx/new.dds"}

    out = gfx_mod.merge_gfx_text(original, entries, _render)

    assert out["new"] == []
    assert out["changed"] == [("GFX_b", "gfx/old.dds")]
    assert out["txt"] == original.replace("gfx/old.dds", '"gfx/new.dds"')


def test_merge_changes_only_the_path_of_a_moved_texture():
    block = (
        'frameAnimatedSpriteType = {\n\t\tname = "GFX_a"\n\t\ttexturefile = "gfx/old.dds"\n'
        '\t\tnoOfFrames = 8\n\t\tanimation = { animationtexturefile = "gfx/glow.dds" }\n\t}'
    )
    original = f"spriteTypes = {{\n\t{block}\n}}\n"

    out = gfx_mod.merge_gfx_text(original, {"GFX_a": "gfx/new.dds"}, _render)

    assert out["changed"] == [("GFX_a", "gfx/old.dds")]
    assert out["changed_txt"] == {"GFX_a": block.replace("gfx/old.dds", "gfx/new.dds")}
    assert out["txt"] == original.replace("gfx/old.dds", "gfx/new.dds")


@pytest.mark.parametrize("kind", ["progressbartype", "circularProgressBarType"])
def test_merge_leaves_sprites_without_a_texturefile_alone(kind):
    original = (
        "spriteTypes = {\n"
        f'\t{kind} = {{ name = "GFX_bar" textureFile1 = "gfx/on.dds" }}\n'
        '\tspriteType = { name = "GFX_blank" }\n'
        "}\n"
    )

    out = gfx_mod.merge_gfx_text(original, {"GFX_bar": "gfx/GFX_bar.dds"}, _render)

    assert (out["new"], out["changed"], out["orphaned"]) == ([], [], [])
    assert out["txt"] == original


def test_subprocess_generator_is_gone():
    assert not hasattr(gfx_mod, "subprocess_generator")


def _plant_merge_mod(root, *, textures, gfx_body=None):
    tex = root / "gfx" / "icons"
    tex.mkdir(parents=True)
    for name in textures:
        (tex / f"{name}.dds").write_bytes(b"x")
    gfx_path = root / "interface" / "icons.gfx"
    gfx_path.parent.mkdir(parents=True, exist_ok=True)
    if gfx_body is not None:
        gfx_path.write_text(gfx_body, encoding="utf-8")
    return tex, gfx_path


def test_generate_gfx_merge_appends_without_writing(tmp_path):
    existing = "spriteTypes = {\n" + _render("GFX_old", "gfx/icons/old.dds") + "}\n"
    _tex, gfx_path = _plant_merge_mod(tmp_path, textures=["old", "new"], gfx_body=existing)
    before = gfx_path.read_text(encoding="utf-8")
    r = generate_gfx_merge(
        tmp_path, texture_dir="gfx/icons", gfx_file="interface/icons.gfx", prefix="GFX_"
    )
    assert r["ok"] is True
    assert r["exists"] is True
    assert r["new"] == ["GFX_new"]
    assert r["orphaned"] == []
    assert "GFX_new" in r["txt"]
    assert r["txt"].startswith("\tspriteType")
    assert r["would_write"] is True
    assert gfx_path.read_text(encoding="utf-8") == before


def test_generate_gfx_merge_new_file_returns_full_document(tmp_path):
    _plant_merge_mod(tmp_path, textures=["only"])
    r = generate_gfx_merge(
        tmp_path, texture_dir="gfx/icons", gfx_file="interface/icons.gfx", prefix="GFX_"
    )
    assert r["ok"] is True
    assert r["exists"] is False
    assert r["txt"].startswith("spriteTypes = {")
    assert r["txt"].rstrip().endswith("}")
    assert 'name = "GFX_only"' in r["txt"]
    assert not (tmp_path / "interface" / "icons.gfx").exists()


def test_generate_gfx_merge_skips_existing_prefix_on_stem(tmp_path):
    _plant_merge_mod(tmp_path, textures=["GFX_already"])
    r = generate_gfx_merge(
        tmp_path, texture_dir="gfx/icons", gfx_file="interface/icons.gfx", prefix="GFX_"
    )
    assert r["new"] == ["GFX_already"]
    assert "GFX_GFX_already" not in r["txt"]


def test_generate_gfx_merge_limit_truncates(tmp_path):
    _plant_merge_mod(tmp_path, textures=["a", "b", "c"])
    r = generate_gfx_merge(
        tmp_path, texture_dir="gfx/icons", gfx_file="interface/icons.gfx", prefix="GFX_", limit=1
    )
    assert r["ok"] is True
    assert r["new_total"] == 3
    assert len(r["new"]) == 1
    assert r["truncated"] is True


def test_generate_gfx_merge_include_file_drops_when_over_budget(tmp_path):
    pad = "# " + ("x" * 120_000) + "\n"
    existing = "spriteTypes = {\n" + pad + "}\n"
    _plant_merge_mod(tmp_path, textures=["a"], gfx_body=existing)
    r = generate_gfx_merge(
        tmp_path,
        texture_dir="gfx/icons",
        gfx_file="interface/icons.gfx",
        prefix="GFX_",
        include_file=True,
    )
    assert r["ok"] is True
    assert r.get("size_truncated") is True
    assert "file_txt" not in r
    assert r["file_txt_dropped"] >= 1
    assert r["returned"] == 1
    assert r["truncated"] is False


def test_generate_gfx_merge_counts_only_lists_kept_under_budget(tmp_path):
    existing = "spriteTypes = {\n" + _render("GFX_old", "x" * BUDGET_BYTES) + "}\n"
    _plant_merge_mod(tmp_path, textures=["old", "new"], gfx_body=existing)

    result = generate_gfx_merge(
        tmp_path, texture_dir="gfx/icons", gfx_file="interface/icons.gfx", prefix="GFX_"
    )

    assert result["changed_total"] == result["changed_dropped"] == 1
    assert "changed" not in result
    assert result["new"] == ["GFX_new"]
    assert result["returned"] == 1
    assert result["truncated"] is True
    assert mcp_result_size(result) <= BUDGET_BYTES


def test_generate_gfx_merge_txt_is_bounded_by_limit(tmp_path):
    _plant_merge_mod(tmp_path, textures=[f"icon_{i:03d}" for i in range(400)])
    r = generate_gfx_merge(
        tmp_path, texture_dir="gfx/icons", gfx_file="interface/icons.gfx", prefix="GFX_", limit=100
    )
    assert r["new_total"] == 400
    assert "txt" in r
    assert r["txt"].count("spriteType = {") == 100
    assert r.get("size_truncated") is None


def test_generate_gfx_merge_txt_pages_rebuild_the_document(tmp_path):
    _plant_merge_mod(tmp_path, textures=["a", "b", "c"])
    first = generate_gfx_merge(
        tmp_path,
        texture_dir="gfx/icons",
        gfx_file="interface/icons.gfx",
        prefix="GFX_",
        limit=2,
        offset=0,
        include_file=True,
    )
    second = generate_gfx_merge(
        tmp_path,
        texture_dir="gfx/icons",
        gfx_file="interface/icons.gfx",
        prefix="GFX_",
        limit=2,
        offset=2,
    )
    assert first["txt"].startswith("spriteTypes = {")
    assert not first["txt"].endswith("}\n}\n")
    assert not second["txt"].startswith("spriteTypes = {")
    assert second["txt"].endswith("}\n}\n")
    assert first["txt"] + second["txt"] == first["file_txt"]


def test_generate_gfx_merge_pages_cut_to_fit_rebuild_the_document(tmp_path):
    _plant_merge_mod(tmp_path, textures=[f"icon_{i:04d}" for i in range(900)])

    def walk(limit):
        pages = []
        offset = 0
        more = True
        while more:
            page = generate_gfx_merge(
                tmp_path,
                texture_dir="gfx/icons",
                gfx_file="interface/icons.gfx",
                prefix="GFX_",
                limit=limit,
                offset=offset,
            )
            assert mcp_result_size(page) <= BUDGET_BYTES
            assert page["txt"].count("spriteType = {") == page["returned"] == len(page["new"]) > 0
            pages.append(page)
            offset = page["offset"] + page["limit"]
            more = page["truncated"]
        return pages

    cut = walk(10_000)
    small = walk(100)

    assert len(cut) < len(small) == 9
    assert cut[0]["size_truncated"] is True
    assert "size_truncated" not in small[0]
    text = "".join(page["txt"] for page in cut)
    assert text == "".join(page["txt"] for page in small)
    assert text.startswith("spriteTypes = {") and text.endswith("}\n}\n")
    past_the_end = generate_gfx_merge(
        tmp_path,
        texture_dir="gfx/icons",
        gfx_file="interface/icons.gfx",
        prefix="GFX_",
        offset=900,
    )
    assert past_the_end["new"] == [] and past_the_end["txt"] == ""


def test_generate_gfx_merge_empty_file_returns_full_document(tmp_path):
    _plant_merge_mod(tmp_path, textures=["only"], gfx_body="")
    r = generate_gfx_merge(
        tmp_path, texture_dir="gfx/icons", gfx_file="interface/icons.gfx", prefix="GFX_"
    )
    assert r["exists"] is True
    assert r["txt"].startswith("spriteTypes = {")
    assert r["txt"].rstrip().endswith("}")


def test_generate_gfx_merge_whitespace_file_returns_full_document(tmp_path):
    _plant_merge_mod(tmp_path, textures=["only"], gfx_body=" \n\t")
    r = generate_gfx_merge(
        tmp_path, texture_dir="gfx/icons", gfx_file="interface/icons.gfx", prefix="GFX_"
    )
    assert r["ok"] is True
    assert r["exists"] is True
    assert r["txt"].startswith("spriteTypes = {")
    assert r["txt"].rstrip().endswith("}")


@pytest.mark.parametrize(
    "gfx_body",
    [
        'spriteType = { name = "GFX_old" texturefile = "gfx/icons/old.dds" }\n',
        "spriteTypes = {\n" + _render("GFX_old", "gfx/icons/old.dds"),
    ],
    ids=["no-root", "root-never-closed"],
)
def test_generate_gfx_merge_refuses_file_without_closed_root(tmp_path, gfx_body):
    _tex, gfx_path = _plant_merge_mod(tmp_path, textures=["old", "new"], gfx_body=gfx_body)
    before = gfx_path.read_bytes()

    r = generate_gfx_merge(
        tmp_path, texture_dir="gfx/icons", gfx_file="interface/icons.gfx", prefix="GFX_"
    )

    assert r == {
        "ok": False,
        "error": "gfx_file has no spriteTypes block",
        "texture_dir": "gfx/icons",
        "gfx_file": "interface/icons.gfx",
    }
    assert gfx_path.read_bytes() == before


_OLD = _render("GFX_old", "gfx/icons/old.dds")


@pytest.mark.parametrize(
    ("gfx_body", "error"),
    [
        pytest.param(
            'note = "never closed\nspriteTypes = {\n' + _OLD + "}\n",
            "gfx_file has an unterminated string at line 1",
            id="stray-quote-before-root",
        ),
        pytest.param(
            "spriteTypes = {\n" + _OLD + '}\nnote = "never closed\n',
            "gfx_file has an unterminated string at line 7",
            id="unterminated-after-root",
        ),
        pytest.param(
            'a = "x\nspriteTypes = {\n' + _OLD + 'b = "y\n}\n',
            "gfx_file has a multi-line string that hides a sprite block at line 1",
            id="two-quotes-hide-the-root",
        ),
        pytest.param(
            'spriteTypes = {\na = "x\ntextSpriteType = { name = GFX_old }\nb = "y\n}\n',
            "gfx_file has a multi-line string that hides a sprite block at line 2",
            id="two-quotes-hide-another-kind",
        ),
    ],
)
def test_generate_gfx_merge_refuses_stray_quotes(tmp_path, gfx_body, error):
    _tex, gfx_path = _plant_merge_mod(tmp_path, textures=["old", "new"], gfx_body=gfx_body)
    before = gfx_path.read_bytes()

    r = generate_gfx_merge(
        tmp_path, texture_dir="gfx/icons", gfx_file="interface/icons.gfx", prefix="GFX_"
    )

    assert r == {
        "ok": False,
        "error": error,
        "texture_dir": "gfx/icons",
        "gfx_file": "interface/icons.gfx",
    }
    assert gfx_path.read_bytes() == before


@pytest.mark.parametrize("kind", gfx_mod.ENTRY_KINDS)
def test_generate_gfx_merge_twice_adds_nothing(tmp_path, kind):
    _tex, gfx_path = _plant_merge_mod(tmp_path, textures=["a", "b"])

    def merge():
        return generate_gfx_merge(
            tmp_path,
            texture_dir="gfx/icons",
            gfx_file="interface/icons.gfx",
            prefix="GFX_",
            kind=kind,
            frames=2,
        )

    first = merge()
    assert first["new"] == ["GFX_a", "GFX_b"]
    gfx_path.write_text(first["txt"], encoding="utf-8")

    second = merge()

    assert second["new"] == second["changed"] == second["orphaned"] == []
    assert second["would_write"] is False


@pytest.mark.parametrize(
    ("option", "error"),
    [
        (
            {"kind": "progressbartype"},
            "Unsupported kind: progressbartype. Use one of: spriteType, ",
        ),
        ({"frames": 0}, "frames must be 1 or more, got 0"),
    ],
)
def test_generate_gfx_merge_refuses_the_options_that_an_entry_cannot_have(tmp_path, option, error):
    _plant_merge_mod(tmp_path, textures=["a"])
    r = generate_gfx_merge(
        tmp_path, texture_dir="gfx/icons", gfx_file="interface/icons.gfx", prefix="GFX_", **option
    )
    assert r["ok"] is False
    assert r["error"].startswith(error)


def test_generate_gfx_merge_paginates_scan_duplicates(tmp_path):
    tex = tmp_path / "gfx" / "icons"
    for sub in ("a", "b"):
        (tex / sub).mkdir(parents=True)
        for i in range(5):
            (tex / sub / f"dup_{i}.dds").write_bytes(b"x")
    r = generate_gfx_merge(
        tmp_path, texture_dir="gfx/icons", gfx_file="interface/icons.gfx", prefix="GFX_", limit=2
    )
    assert r["scanned"] == 10
    assert r["scan_duplicate_total"] == 5
    assert len(r["scan_duplicates"]) == 2
    assert r["truncated"] is True


def test_generate_gfx_merge_missing_dir(tmp_path):
    r = generate_gfx_merge(
        tmp_path, texture_dir="gfx/missing", gfx_file="interface/icons.gfx", prefix="GFX_"
    )
    assert r["ok"] is False
    assert "not a directory" in r["error"]
    assert r["texture_dir"] == "gfx/missing"


def test_generate_gfx_merge_rejects_path_escape(tmp_path):
    r = generate_gfx_merge(
        tmp_path, texture_dir="../outside", gfx_file="interface/icons.gfx", prefix="GFX_"
    )
    assert r["ok"] is False
    assert "escapes mod root" in r["error"]


def test_generate_gfx_merge_rejects_gfx_file_escape(tmp_path):
    tex = tmp_path / "gfx"
    tex.mkdir()
    (tex / "a.dds").write_bytes(b"x")
    r = generate_gfx_merge(tmp_path, texture_dir="gfx", gfx_file="../outside.gfx", prefix="GFX_")
    assert r["ok"] is False
    assert "gfx_file escapes mod root" in r["error"]


@pytest.mark.parametrize(
    ("texture_dir", "gfx_file", "error"),
    [
        (" ", "interface/icons.gfx", "texture_dir is required"),
        ("gfx", "", "gfx_file is required"),
    ],
)
def test_generate_gfx_merge_requires_both_paths(tmp_path, texture_dir, gfx_file, error):
    r = generate_gfx_merge(tmp_path, texture_dir=texture_dir, gfx_file=gfx_file, prefix="GFX_")

    assert r == {"ok": False, "error": error, "texture_dir": texture_dir, "gfx_file": gfx_file}


@pytest.mark.integration
def test_integration_the_mods_validators_accept_the_default_output(real_mod_root, tmp_path):
    copy_tools(real_mod_root, tmp_path)
    # Everything the validators look names up in, without the content they would check.
    written_below = shutil.ignore_patterns("decisions", "ideas", "national_focus")
    shutil.copytree(real_mod_root / "common", tmp_path / "common", ignore=written_below)
    shutil.copytree(real_mod_root / "interface", tmp_path / "interface")

    effect = "add_political_power = 50"
    focuses = [
        generate_focus(id="FRA_draft", tag="FRA"),
        generate_focus(id="FRA_draft_two", tag="FRA", y=2, completion_reward=effect),
    ]
    events = [
        generate_event(namespace="draft", number=1),
        generate_event(namespace="draft", number=2, options=[{"effects": effect}, {}]),
        generate_event(namespace="draft", number=3, kind="news_event"),
    ]
    decisions = [
        generate_decision(id="FRA_draft_decision"),
        generate_decision(
            id="FRA_draft_decision_two", complete_effect=effect, days_remove=5, remove_effect=effect
        ),
    ]
    ideas = [
        generate_idea(id="FRA_draft_idea"),
        generate_idea(id="FRA_draft_idea_two", tag="FRA", modifier="stability_factor = 0.05"),
    ]
    drafts = {
        "common/national_focus/draft_focuses.txt": ("focus_tree = {\n\tid = draft", focuses, "}"),
        "events/draft_events.txt": ("add_namespace = draft", events, ""),
        "common/decisions/draft_decisions.txt": ("FRA_draft_category = {", decisions, "}"),
        "common/ideas/draft_ideas.txt": ("ideas = {\n\tcountry = {", ideas, "\t}\n}"),
    }
    for relpath, (start, blocks, end) in drafts.items():
        path = tmp_path / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        text = "\n\n".join([start, *(made["txt"] for made in blocks), end])
        path.write_text(text, encoding="utf-8")

    runner = ValidatorRunner(tmp_path)
    errors = []
    for name in ("common_mistakes", "decisions", "events", "focus_tree", "ideas", "style"):
        result = runner.run(name, files=list(drafts))
        assert result["ok"], result
        errors += [issue for issue in result["issues"] if issue["severity"] == "error"]

    assert not errors, errors
