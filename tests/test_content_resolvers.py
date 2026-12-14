"""Parsed decision fields, AI rule links and scripted GUI bindings."""

from md_mcp.indexes import (
    AiStrategyIndex,
    DecisionCategoryIndex,
    DecisionIndex,
    ScriptedEffectIndex,
    ScriptedGuiIndex,
    ScriptedTriggerIndex,
)
from md_mcp.tools.resolver_tools import (
    resolve_ai_strategy_tool,
    resolve_decision_category_tool,
    resolve_decision_tool,
    resolve_scripted_gui_tool,
)
from tests.support.indexes import force_refresh, write_stepped


def test_decision_details_and_separate_category_namespace(tmp_path, cache_dir):
    category = tmp_path / DecisionCategoryIndex.subdir / "TST.txt"
    write_stepped(
        category,
        """TST_group = {
            allowed = { tag = TST }
            visible = { always = yes }
            icon = category_icon
            extra = { not_a_decision = yes }
        }""",
        1,
    )
    long_gate = "nested = { always = yes } " * 100
    write_stepped(
        tmp_path / DecisionIndex.subdir / "TST.txt",
        """TST_group = {
            TST_choice = {
                cost = 0 days_remove = days_variable fire_only_once = no ai_will_do = { }
                visible = { always = no }
                available = { LONG_GATE }
                target_root_trigger = { has_war = yes }
            }
            TST_empty = { }
        }""".replace("LONG_GATE", long_gate),
        1,
    )
    decisions = DecisionIndex(tmp_path, cache_dir)
    assert decisions.list_keys() == ["TST_choice", "TST_empty"]
    result = resolve_decision_tool("TST_choice", decisions)
    assert result["line"] == 2 and result["category"] == "TST_group"
    parsed = result["parsed"]
    assert parsed["cost"] == 0 and parsed["days_remove"] == "days_variable"
    assert parsed["fire_only_once"] is False and parsed["ai_will_do"] is True
    assert parsed["visible"] == "{ always = no }"
    assert parsed["target_root_trigger"] == "{ has_war = yes }"
    assert len(parsed["available"]) == 240 and parsed["available"].endswith("...")
    empty = resolve_decision_tool("TST_empty", decisions)["parsed"]
    assert empty["fire_only_once"] is None and empty["ai_will_do"] is False
    group = resolve_decision_category_tool("TST_group", DecisionCategoryIndex(tmp_path, cache_dir))
    assert group["file"] == category.relative_to(tmp_path).as_posix()
    assert group["parsed"] == {
        "allowed": "{ tag = TST }",
        "visible": "{ always = yes }",
        "icon": "category_icon",
    }


def test_strategy_links_only_existing_country_rules(tmp_path, cache_dir):
    mod = tmp_path / "mod"
    overlay = tmp_path / "overlay"
    rules = "common/game_rules/00_game_rules.txt"
    write_stepped(overlay / rules, "# TST_ai_behavior = { }\nTST_ai_behavior = { }", 1)
    write_stepped(
        mod / AiStrategyIndex.subdir / "shared.txt",
        """plan = {
            allowed = { original_tag = TST }
            enable = { has_war = yes }
            ai_strategy = { id = not_a_plan }
        }
        XYZ_plan = { }
        generic = { }""",
        1,
    )
    index = AiStrategyIndex(mod, cache_dir, submod_root=overlay)
    assert index.list_keys() == ["XYZ_plan", "generic", "plan"]
    result = resolve_ai_strategy_tool("plan", index)
    assert result["enable"] == "{ has_war = yes }"
    assert result["ai_behavior"] == {
        "id": "TST_ai_behavior",
        "file": rules,
        "line": 2,
        "ai_path_report": {"tag": "TST"},
    }
    assert resolve_ai_strategy_tool("XYZ_plan", index)["ai_behavior"] is None
    assert resolve_ai_strategy_tool("generic", index)["ai_behavior"] is None


def test_scripted_gui_paginates_bindings_and_resolves_current_calls(fake_mod_root, cache_dir):
    root = fake_mod_root
    write_stepped(
        root / ScriptedGuiIndex.subdir / "panels.txt",
        """not_a_gui = { }
        scripted_gui = {
            panel = {
                window_name = "test_window"
                context_type = decision_category
                visible = { TST_test_trigger = yes }
                effects = {
                    left_click = {
                        if = { limit = { TST_test_trigger = yes } TST_test_effect = yes }
                    }
                    right_click = { new_effect = yes }
                }
                triggers = { left_visible = { always = yes } }
            }
        }
        scripted_gui = { other = { } }""",
        1,
    )
    gui = ScriptedGuiIndex(root, cache_dir)
    effects = ScriptedEffectIndex(root, cache_dir)
    triggers = ScriptedTriggerIndex(root, cache_dir)
    assert gui.list_keys() == ["other", "panel"]
    result = resolve_scripted_gui_tool("panel", gui, effects, triggers, limit=1)
    assert result["window_name"] == "test_window" and result["context_type"] == "decision_category"
    assert result["effects"] == ["left_click"] and result["effects_truncated"]
    assert result["effects_total"] == 2 and result["triggers"] == ["left_visible"]
    assert result["scripted_effects"] == ["TST_test_effect"]
    assert result["scripted_triggers"] == ["TST_test_trigger"]
    write_stepped(root / effects.subdir / "added.txt", "new_effect = { }", 1)
    write_stepped(root / triggers.subdir / "bad.txt", "bad = {", 1)
    force_refresh(effects)
    force_refresh(triggers)
    page = resolve_scripted_gui_tool("panel", gui, effects, triggers, offset=1)
    assert page["effects"] == ["right_click"] and not page["effects_truncated"]
    assert page["scripted_effects"] == ["new_effect"]
    assert page["index_errors"]["scripted_triggers"]["total"] == 1
