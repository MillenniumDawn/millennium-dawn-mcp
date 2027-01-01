"""MCP protocol round-trip tests.

Builds the server with MCPServer's in-process API and calls every tool and
resource through it. Tool logic is tested directly in each tool's own module.
This file covers what only the server adds: registration, the parameters
agents see, argument forwarding, server-owned state, and the worker pool.
"""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, cast

import pytest
from mcp.server.mcpserver.exceptions import ResourceError, ResourceNotFoundError, ToolError

from md_mcp import __version__
from md_mcp import server as server_module
from md_mcp.config import Settings
from md_mcp.server import build_server
from tests.support.indexes import write_stepped
from tests.support.mcp_protocol import tool_payload
from tests.support.mod import in_process_settings


def _call(server, name: str, arguments: dict) -> dict:
    """Call a tool through MCPServer and decode its structured payload."""
    result = asyncio.run(server.call_tool(name, arguments))
    return tool_payload(result)


@pytest.fixture
def server_factory():
    instances = []

    def create(settings):
        instance = build_server(settings)
        instances.append(instance)
        return instance

    try:
        yield create
    finally:
        for instance in instances:
            cast(Any, instance)._md_blocking_tools.close()


@pytest.fixture
def server(fake_mod_root, cache_dir, server_factory):
    return server_factory(in_process_settings(fake_mod_root, cache_dir))


@pytest.fixture(scope="module")
def shared_server(shared_fake_mod_root):
    """One server for the tables below, whose calls never write to the mod.

    Building a server per row costs about 45 ms a row: 2.8 s for the tables, against 0.4 s shared.
    """
    cache_dir = shared_fake_mod_root.parent / ".md-mcp-cache"
    with pytest.MonkeyPatch.context() as patch:
        # As under `md-mcp serve`: this server's worker threads outlive a row,
        # so an index build must never fork while it is up.
        patch.setenv("MD_MCP_SERIAL_PARSE", "1")
        instance = build_server(in_process_settings(shared_fake_mod_root, cache_dir))
        yield instance
        cast(Any, instance)._md_blocking_tools.close()


def _overlay_settings(mod_root, cache_dir, submod_root) -> Settings:
    return Settings(
        mod_root=mod_root,
        vanilla_path=None,
        cache_dir=cache_dir,
        validator_mode="in_process",
        default_lang="en",
        submod_root=submod_root,
    )


# Every registered tool with the parameters an agent sees. A bare name is
# required and `name=default` is optional. Server-owned arguments (settings,
# indexes, the `kind` of a definition finder) must not appear.
TOOL_SIGNATURES = {
    "resolve_focus": "focus_id",
    "resolve_loc": "key=None, lang=None, keys=None, offset=None",
    "resolve_sprite": "name",
    "resolve_event": "event_id",
    "resolve_decision": "decision_id",
    "resolve_decision_category": "category_id",
    "resolve_mio": "mio_id, limit=50, offset=0",
    "resolve_ai_strategy": "strategy_id",
    "resolve_scripted_gui": "gui_id, limit=50, offset=0",
    "resolve_idea": "idea_id",
    "resolve_country_tag": "tag",
    "resolve_character": "character_id",
    "resolve_trait": "trait_id",
    "resolve_scripted_effect": "effect_id",
    "resolve_scripted_trigger": "trigger_id",
    "resolve_on_action": "on_action_id",
    "resolve_technology": "technology_id",
    "resolve_dynamic_modifier": "modifier_id",
    "resolve_modifier_definition": "modifier_id",
    "resolve_country_history": "tag",
    "resolve_division_template": "template_id",
    "resolve_oob": "oob_id",
    "show_definition": "kind, id, offset=None",
    "parse_file": "path, max_bytes=500000, top_level_only=False",
    "parse_string": "text",
    "find_focuses": "tag=None, has_prereq=None, mutex_with=None, kind=None, limit=200, offset=0",
    "find_country_tags": "query=None, limit=200, offset=0",
    "find_characters": "query=None, limit=200, offset=0",
    "find_traits": "query=None, limit=200, offset=0",
    "find_scripted_effects": "query=None, limit=200, offset=0",
    "find_scripted_triggers": "query=None, limit=200, offset=0",
    "find_mios": "query=None, limit=50, offset=0",
    "find_on_actions": "query=None, limit=200, offset=0",
    "find_technologies": "query=None, limit=200, offset=0",
    "find_dynamic_modifiers": "query=None, limit=200, offset=0",
    "find_modifier_definitions": "query=None, limit=200, offset=0",
    "find_country_histories": "query=None, limit=200, offset=0",
    "find_division_templates": "query=None, limit=200, offset=0",
    "find_oobs": "query=None, limit=200, offset=0",
    "lookup_docs": "kind, key=None, limit=100, offset=0, content_offset=None, content_limit=None",
    "find_references": (
        "kind, target, limit=100, offset=0, snippet_chars=120, files_only=False, action=None"
    ),
    "find_unreferenced": "kind, file, limit=200, offset=0, include_hits=False",
    "list_country_content": "tag, include=None, limit_per_category=100",
    "check_equipment_variant": "text, limit=100, offset=0",
    "validate": (
        "validator=None, staged_only=False, files=None, strict=False, severity_min='info', "
        "limit=500, counts_only=False, delta=False, baseline=None"
    ),
    "validate_list": "limit=200, offset=0",
    "lint": (
        "mode='changed', files=None, checks=None, validators=None, severity_min='info', "
        "limit=500, counts_only=False"
    ),
    "review_branch": "base='main', offset=None",
    "fix_lint": (
        "fixer, path=None, content=None, offset=None, fix_indent=None, "
        "collapse_comment_alignment=False"
    ),
    "generate_focus": (
        "id, tag, x=0, y=1, cost=10, icon=None, relative_position_id=None, "
        "prerequisites=None, mutually_exclusive=None, search_filters=None, available=None, "
        "completion_reward=None, ai_base=1, title=None, description=None"
    ),
    "generate_event": (
        "namespace, number, kind='country_event', is_triggered_only=True, "
        "fire_only_once=False, picture=None, trigger=None, immediate=None, options=None, "
        "title=None, description=None"
    ),
    "generate_decision": (
        "id, tag=None, icon=None, cost=25, days_remove=None, days_re_enable=None, "
        "allowed=None, visible=None, available=None, complete_effect=None, "
        "remove_effect=None, cancel_trigger=None, state_target=False, "
        "target_root_trigger=None, target_trigger=None, ai_base=1, title=None, description=None"
    ),
    "generate_idea": (
        "id, tag=None, picture=None, modifier=None, research_bonus=None, "
        "equipment_bonus=None, targeted_modifier=None, allowed=None, available=None, "
        "cancel=None, cost=None, removal_cost=-1, title=None, description=None"
    ),
    "generate_gfx_entry": (
        "name, texturefile, kind='spriteType', frames=None, legacy_lazy_load=False"
    ),
    "generate_gfx_merge": (
        "texture_dir, gfx_file, prefix, kind='spriteType', frames=None, "
        "legacy_lazy_load=False, protected=None, limit=100, offset=0, include_file=False"
    ),
    "generate_loc_stub": "keys, lang='l_english', include_header=True, bom_prefix=False",
    "generate_missing_loc": (
        "focus_ids=None, event_ids=None, lang='en', limit=200, offset=0, "
        "bom_prefix=False, file=None, target_file=None"
    ),
    "standardize": "content=None, path=None, content_type=None, offset=None",
    "rename_focus_ids": "focus_file, tag, loc_file=None, path=None, limit=50, offset=0",
    "transform_content": (
        "transform, content=None, path=None, mapping='', tag='', action='add', "
        "content_type='focus', offset=None"
    ),
    "tick_audit": (
        "tag=None, list=None, cadence=None, tree=False, node_limit=100, limit=20, offset=0, "
        "flamegraph=False"
    ),
    "tick_spot_check": "files, scope=None, limit=100, offset=0",
    "estimate_gdp": "tag",
    "event_load": "tag='USA', window=45, threshold=3, limit=20, offset=0",
    "summarize_game_log": (
        "path, top=15, limit=100, offset=0, countries=None, since=None, until=None"
    ),
    "focus_pacing": "path, section='countries', gap_days=90, max_gaps=0, limit=10, offset=0",
    "content_coverage": "path, tag, section='never_fired', limit=10, offset=0",
    "economy_trend": "path, section='years', inflation_above=10.0, months=12, limit=10, offset=0",
    "benchmark_report": "path, section='world', limit=10, offset=0",
    "script_test_report": "path, section='tests', min_runs=1, limit=10, offset=0",
    "inspect_save": "path, tag, section='states', limit=10, offset=0",
    "save_structure": "path, limit=10, offset=0",
    "save_integrity": "path, limit=10, offset=0",
    "ai_path_report": "tag, section=None, limit=15, offset=0",
    "focus_reward_audit": "tag, section='branches', limit=10, offset=0",
    "validation_timing_summary": "content, limit=20, offset=0, include_steps=False",
    "calculate_days": "year, month, day",
    "focus_graph": (
        "tag, detail='summary', focus_ids=None, node_limit=100, edge_limit=500, "
        "include_edges=True, include_nodes=True"
    ),
    "check_refs": "tag=None, files=None, kinds=None, limit=200, offset=0, counts_only=False",
    "focus_layout": "tag=None, file=None, include_positions=False, limit=300, offset=0",
    "suggest_focus_position": "parent, file=None, count=3, below=1",
    "render_focus_tree": (
        "tree=None, file=None, tag=None, country=None, completed=None, date=None, focus_ids=None, "
        "region=None, margin=2, hide_branches=None, highlight=None, labels='both', format='png', "
        "scale=None, ref=None, limit=20"
    ),
    "focus_overlap_scenarios": (
        "file, tag, completed=None, date=None, include_positions=False, region=None, "
        "adjacent=False, limit=50, offset=0"
    ),
    "diff_summary": "base='main', kinds=None, with_ids=True, limit=200, offset=0",
    "changelog_preflight": "base='main', limit=20, offset=0",
    "check_encoding": "files=None, limit=200, offset=0",
    "check_attribution_labels": "content, limit=50, offset=0",
}


def _signature(tool) -> str:
    schema = tool.input_schema
    required = set(schema.get("required", ()))
    return ", ".join(
        name if name in required else f"{name}={prop.get('default')!r}"
        for name, prop in schema["properties"].items()
    )


def test_the_server_tells_clients_its_version(shared_server):
    assert shared_server.version == __version__


def test_tool_signatures(shared_server):
    tools = asyncio.run(shared_server.list_tools())

    assert {tool.name: _signature(tool) for tool in tools} == TOOL_SIGNATURES


@pytest.mark.parametrize(
    ("tool_name", "arguments", "helper_name", "expected_args", "expected_kwargs"),
    [
        (
            "tick_audit",
            {"tag": "TST", "limit": 7, "offset": 2, "flamegraph": True},
            "tick_audit_tool",
            (),
            {
                "tag": "TST",
                "list": None,
                "cadence": None,
                "tree": False,
                "flamegraph": True,
                "node_limit": 100,
                "limit": 7,
                "offset": 2,
            },
        ),
        ("estimate_gdp", {"tag": "TST"}, "estimate_gdp_tool", ("TST",), {}),
        (
            "summarize_game_log",
            {
                "path": "/tmp/game.log",
                "top": 4,
                "limit": 8,
                "offset": 3,
                "countries": ["Testland"],
                "since": "1936.1.1",
                "until": "1936.2.1",
            },
            "game_log_summary_tool",
            ("/tmp/game.log",),
            {
                "uploads_dir": None,
                "top": 4,
                "limit": 8,
                "offset": 3,
                "countries": ["Testland"],
                "since": "1936.1.1",
                "until": "1936.2.1",
            },
        ),
    ],
)
def test_analysis_wrappers_offload_and_forward_arguments(
    server,
    cache_dir,
    monkeypatch,
    tool_name,
    arguments,
    helper_name,
    expected_args,
    expected_kwargs,
):
    started = threading.Event()
    release = threading.Event()
    forwarded: dict[str, Any] = {}

    def slow_helper(mod_root, *args, **kwargs):
        forwarded.update(mod_root=mod_root, args=args, kwargs=kwargs)
        started.set()
        assert release.wait(5), "test did not release the blocking helper"
        return {"ok": True, "tool": tool_name}

    monkeypatch.setattr(server_module, helper_name, slow_helper)

    async def exercise():
        slow = asyncio.create_task(server.call_tool(tool_name, arguments))
        try:
            assert await asyncio.to_thread(started.wait, 5)
            fast = await asyncio.wait_for(
                server.call_tool("calculate_days", {"year": 2000, "month": 1, "day": 1}),
                timeout=2,
            )
            assert tool_payload(fast) == {"ok": True, "days": 0}
            assert not slow.done()
        finally:
            release.set()
        result = await slow
        assert tool_payload(result) == {"ok": True, "tool": tool_name}

    asyncio.run(exercise())
    assert forwarded["mod_root"] is not None
    assert forwarded["args"] == expected_args
    if tool_name == "tick_audit":
        expected_kwargs = {**expected_kwargs, "cache_dir": cache_dir}
    assert forwarded["kwargs"] == expected_kwargs


def _found(ident: str, kind: str, file: str, line: int, **extra) -> dict:
    return {
        "ok": True,
        "total": 1,
        "matches": [{"id": ident, "kind": kind, "file": file, "line": line, **extra}],
    }


# One call per tool against the fake mod: (arguments, top-level fields the
# payload must carry). The fields show that the arguments reached the tool and,
# for index-backed tools, that the right index did. A tool whose upstream script
# the fake mod lacks answers with a shaped error; the tests after the tables
# cover the mod root and the rest of the server's own state.
TOOL_CALLS: dict[str, tuple[dict, dict]] = {
    "resolve_focus": (
        {"focus_id": "TST_root"},
        {"ok": True, "id": "TST_root", "file": "common/national_focus/test.txt"},
    ),
    "resolve_loc": ({"key": "TST_root"}, {"ok": True, "value": "The Root Focus"}),
    "resolve_sprite": (
        {"name": "GFX_test_sprite_one"},
        {"ok": True, "texturefile": "gfx/test/one.dds"},
    ),
    "resolve_event": ({"event_id": "Testns.1"}, {"ok": True, "namespace": "Testns"}),
    "resolve_decision": (
        {"decision_id": "TST_simple_decision"},
        {"ok": True, "category": "TST_category"},
    ),
    "resolve_decision_category": (
        {"category_id": "missing"},
        {"ok": False, "error": "Decision category not found"},
    ),
    "resolve_mio": ({"mio_id": "missing"}, {"ok": False, "error": "MIO not found"}),
    "resolve_ai_strategy": (
        {"strategy_id": "missing"},
        {"ok": False, "error": "AI strategy not found"},
    ),
    "resolve_scripted_gui": (
        {"gui_id": "missing"},
        {"ok": False, "error": "Scripted GUI not found"},
    ),
    "resolve_idea": ({"idea_id": "TST_simple_idea"}, {"ok": True, "category": "country"}),
    "resolve_country_tag": (
        {"tag": "TST"},
        {"ok": True, "country_file": "countries/Testland.txt"},
    ),
    "resolve_character": (
        {"character_id": "TST_test_character"},
        {"ok": True, "kind": "character"},
    ),
    "resolve_trait": ({"trait_id": "TST_test_trait"}, {"ok": True, "kind": "trait"}),
    "resolve_scripted_effect": (
        {"effect_id": "TST_test_effect"},
        {"ok": True, "kind": "scripted_effect"},
    ),
    "resolve_scripted_trigger": (
        {"trigger_id": "TST_test_trigger"},
        {"ok": True, "kind": "scripted_trigger"},
    ),
    "resolve_on_action": (
        {"on_action_id": "missing"},
        {"ok": False, "error": "On-action not found"},
    ),
    "resolve_technology": (
        {"technology_id": "missing"},
        {"ok": False, "error": "Technology not found"},
    ),
    "resolve_dynamic_modifier": (
        {"modifier_id": "missing"},
        {"ok": False, "error": "Dynamic modifier not found"},
    ),
    "resolve_modifier_definition": (
        {"modifier_id": "missing"},
        {"ok": False, "error": "Modifier definition not found"},
    ),
    "resolve_country_history": (
        {"tag": "ZZZ"},
        {"ok": False, "error": "Country history not found"},
    ),
    "resolve_division_template": (
        {"template_id": "missing"},
        {"ok": False, "error": "Division template not found"},
    ),
    "resolve_oob": ({"oob_id": "missing"}, {"ok": False, "error": "OOB not found"}),
    "show_definition": (
        {"kind": "idea", "id": "TST_simple_idea"},
        {"ok": True, "file": "common/ideas/test_ideas.txt", "txt_next_offset": None},
    ),
    "parse_file": (
        {"path": "common/national_focus/test.txt", "top_level_only": True},
        {
            "ok": True,
            "top_level": [{"name": "focus_tree", "line": 1}, {"name": "shared_focus", "line": 54}],
        },
    ),
    "parse_string": ({"text": "a = 1"}, {"ok": True}),
    "find_mios": ({}, {"ok": True, "total": 0}),
    "find_on_actions": ({}, {"ok": True}),
    "find_technologies": ({}, {"ok": True}),
    "find_dynamic_modifiers": ({}, {"ok": True}),
    "find_modifier_definitions": ({}, {"ok": True}),
    "find_country_histories": ({}, {"ok": True}),
    "find_division_templates": ({}, {"ok": True}),
    "find_oobs": ({}, {"ok": True}),
    # Numeric strings must pass the protocol's argument validation.
    "find_focuses": (
        {"has_prereq": "TST_root", "limit": "1", "offset": 1},
        {
            "ok": True,
            "partial": False,
            "skipped_files": 0,
            "skipped_records": 0,
            "total": 2,
            "returned": 1,
            "truncated": False,
            "matches": [
                {
                    "id": "TST_branch_b",
                    "file": "common/national_focus/test.txt",
                    "line": 39,
                    "kind": "focus_tree",
                }
            ],
        },
    ),
    "find_country_tags": (
        {"query": "TST"},
        _found(
            "TST",
            "country_tag",
            "common/country_tags/test_tags.txt",
            1,
            country_file="countries/Testland.txt",
        ),
    ),
    "find_characters": (
        {"query": "test", "limit": 1},
        _found("TST_test_character", "character", "common/characters/TST.txt", 2),
    ),
    "find_traits": (
        {"query": "test"},
        _found("TST_test_trait", "trait", "common/country_leader/TST_traits.txt", 2),
    ),
    "find_scripted_effects": (
        {"query": "test"},
        _found("TST_test_effect", "scripted_effect", "common/scripted_effects/test_effects.txt", 1),
    ),
    "find_scripted_triggers": (
        {"query": "test"},
        _found(
            "TST_test_trigger", "scripted_trigger", "common/scripted_triggers/test_triggers.txt", 1
        ),
    ),
    "lookup_docs": ({"kind": "doc"}, {"ok": False, "file": ".claude/docs"}),
    "find_references": ({"kind": "focus", "target": "TST_root"}, {"ok": True, "total": 4}),
    "find_unreferenced": (
        {"kind": "scripted_effect", "file": "common/scripted_effects/test_effects.txt"},
        {
            "ok": True,
            "file": "common/scripted_effects/test_effects.txt",
            "total": 1,
            "unreferenced": ["TST_test_effect"],
        },
    ),
    # One sample per index shows each index reached its own parameter.
    "list_country_content": (
        {"tag": "TST"},
        {
            "ok": True,
            "focuses_sample": ["TST_branch_a", "TST_branch_b", "TST_root", "TST_shared"],
            "decisions_sample": ["TST_simple_decision", "TST_targeted_decision"],
            "ideas_sample": ["TST_acme_tanks", "TST_another_idea", "TST_simple_idea"],
            "country_tags_sample": ["TST"],
            "characters_sample": ["TST_test_character"],
            "traits_sample": ["TST_test_trait"],
            "scripted_effects_sample": ["TST_test_effect"],
            "scripted_triggers_sample": ["TST_test_trigger"],
        },
    ),
    "check_equipment_variant": (
        {"text": "create_equipment_variant = { type = x }"},
        {"ok": False, "error": "create_equipment_variant requires a modules block."},
    ),
    "validate": (
        {},
        {
            "ok": False,
            "validators": [],
            "error": "No validators found in tools/validation/. Check MD_MOD_ROOT.",
        },
    ),
    "validate_list": ({"limit": "1", "offset": 0}, {"ok": True, "total": 0, "returned": 0}),
    "lint": (
        {"mode": "all", "validators": []},
        {"ok": False, "mode": "all", "validators_run": []},
    ),
    "review_branch": ({}, {"ok": False, "base": "main"}),
    "fix_lint": ({"fixer": "styling", "content": "a\n"}, {"ok": False, "fixer": "styling"}),
    "generate_focus": (
        {"id": "TST_new", "tag": "TST"},
        {
            "loc_yml_keys": [
                {"key": "TST_new", "value": "New"},
                {"key": "TST_new_desc", "value": "TODO: focus description."},
            ]
        },
    ),
    "generate_event": (
        {"namespace": "Testns", "number": 2},
        {"namespace_directive": "add_namespace = Testns"},
    ),
    "generate_decision": (
        {"id": "TST_new_decision"},
        {
            "loc_yml_keys": [
                {"key": "TST_new_decision", "value": "Tst New Decision"},
                {"key": "TST_new_decision_desc", "value": "TODO: decision description."},
            ]
        },
    ),
    "generate_idea": (
        {"id": "TST_new_idea"},
        {"txt": "\t\tTST_new_idea = {\n\t\t\tpicture = WIP_idea\n\t\t}"},
    ),
    "generate_gfx_entry": (
        {"name": "GFX_new", "texturefile": "gfx/new.dds"},
        {"txt": '\tspriteType = {\n\t\tname = "GFX_new"\n\t\ttexturefile = "gfx/new.dds"\n\t}'},
    ),
    "generate_gfx_merge": (
        {
            "texture_dir": "gfx/test",
            "gfx_file": "interface/test_sprites.gfx",
            "prefix": "GFX_test_sprite_",
        },
        {"ok": False, "error": "texture_dir is not a directory: gfx/test"},
    ),
    "generate_loc_stub": (
        {"keys": [{"key": "TST_new", "value": "New"}]},
        {"txt": 'l_english:\n TST_new: "New"\n'},
    ),
    "generate_missing_loc": (
        {"focus_ids": ["TST_unindexed"]},
        {"ok": True, "complete": False, "partial": True},
    ),
    "standardize": (
        {"content": "focus = { id = TST_new }\n", "content_type": "focus"},
        {"ok": False},
    ),
    "rename_focus_ids": (
        {"focus_file": "common/national_focus/test.txt", "tag": "TST"},
        {"ok": False},
    ),
    "transform_content": (
        {"content": "not a transform", "transform": "unknown"},
        {"ok": False, "error": "Unsupported transform: unknown"},
    ),
    "tick_audit": ({}, {"ok": False}),
    "tick_spot_check": ({"files": ["events/test.txt"]}, {"ok": False}),
    "estimate_gdp": ({"tag": "TST"}, {"ok": False}),
    "event_load": ({}, {"ok": False}),
    "summarize_game_log": (
        {"path": "relative.log"},
        {"ok": False, "error": "path must be an absolute path"},
    ),
    "focus_pacing": ({"path": "game.log"}, {"ok": False}),
    "content_coverage": ({"path": "game.log", "tag": "TST"}, {"ok": False}),
    "economy_trend": ({"path": "game.log"}, {"ok": False}),
    "benchmark_report": ({"path": "game.log"}, {"ok": False}),
    "script_test_report": ({"path": "tests.log"}, {"ok": False}),
    "inspect_save": ({"path": "test.hoi4", "tag": "TST"}, {"ok": False}),
    "save_structure": ({"path": "test.hoi4"}, {"ok": False}),
    "save_integrity": ({"path": "test.hoi4"}, {"ok": False}),
    "ai_path_report": ({"tag": "TST"}, {"ok": False}),
    "focus_reward_audit": ({"tag": "TST"}, {"ok": False}),
    "validation_timing_summary": (
        {"content": "{}", "include_steps": True},
        {"ok": False, "unsupported": True},
    ),
    "calculate_days": ({"year": 2001, "month": 1, "day": 1}, {"ok": True, "days": 365}),
    "focus_graph": (
        {"tag": "TST"},
        {"ok": True, "node_count": 4, "roots": ["TST_root", "TST_shared"]},
    ),
    "check_refs": ({"tag": "TST"}, {"ok": True, "files_scanned": 1, "total_unresolved": 4}),
    "focus_layout": ({"tag": "TST"}, {"ok": True, "focus_count": 3}),
    "suggest_focus_position": ({"parent": "TST_root"}, {"ok": True, "parent": "TST_root"}),
    "render_focus_tree": (
        {"tag": "TST", "format": "html"},
        {"ok": True, "country": "TST", "source": "working tree"},
    ),
    "focus_overlap_scenarios": (
        {"file": "common/national_focus/test.txt", "tag": "TST"},
        {"ok": False, "unsupported": True},
    ),
    # The fake mod is not a git repository.
    "diff_summary": ({}, {"ok": False, "error": "git diff failed — is this a git repo?"}),
    "changelog_preflight": ({}, {"ok": False, "error": "git diff failed — is this a git repo?"}),
    "check_encoding": (
        {"files": ["common/national_focus/test.txt"], "limit": "1", "offset": 0},
        {"ok": True, "checked": 1, "total": 0},
    ),
    "check_attribution_labels": (
        {"content": "No explicit attribution label here."},
        {"ok": False, "unsupported": True},
    ),
}


@pytest.mark.parametrize("name", TOOL_SIGNATURES)
def test_tool_round_trips(shared_server, name):
    arguments, expected = TOOL_CALLS[name]

    payload = _call(shared_server, name, arguments)

    assert {key: payload.get(key) for key in expected} == expected


@pytest.mark.parametrize(
    ("uri", "fragment"),
    [
        ("md://focus/TST_root", "id = TST_root"),
        ("md://loc/TST_root", "The Root Focus"),
        ("md://sprite/GFX_test_sprite_one", 'name = "GFX_test_sprite_one"'),
        ("md://event/Testns.1", "id = Testns.1"),
        ("md://decision/TST_simple_decision", "TST_simple_decision = {"),
        ("md://idea/TST_simple_idea", "TST_simple_idea = {"),
    ],
)
def test_resource_round_trips(shared_server, uri, fragment):
    contents = asyncio.run(shared_server.read_resource(uri))

    text = contents[0].content if hasattr(contents[0], "content") else str(contents[0])
    assert fragment in text


def test_resource_reports_a_parse_failure_after_indexing(server, fake_mod_root, monkeypatch):
    uri = "md://focus/TST_root"
    asyncio.run(server.read_resource(uri))
    monkeypatch.setattr("md_mcp.indexes.base.StaleCheck.should_check", lambda self: False)
    (fake_mod_root / "common/national_focus/test.txt").write_text("focus_tree = {")
    with pytest.raises(ResourceError, match=r"parse 'TST_root'.*Expect"):
        asyncio.run(server.read_resource(uri))


@pytest.mark.parametrize("uri", ["md://focus/missing", "md://loc/missing", "md://idea/missing"])
def test_resource_miss_names_the_missing_id(shared_server, uri):
    with pytest.raises(ResourceNotFoundError, match="'missing' not found"):
        asyncio.run(shared_server.read_resource(uri))


@pytest.mark.parametrize(
    ("name", "missing"),
    [
        ("standardize", "standardization"),
        ("rename_focus_ids", "rename_focus_ids.py"),
        ("tick_audit", "tick_audit.py"),
        ("tick_spot_check", "tick_audit.py"),
        ("estimate_gdp", "estimate_gdp.py"),
        ("event_load", "event_load.py"),
        ("ai_path_report", "ai_path_report.py"),
        ("focus_reward_audit", "focus_reward_audit.py"),
        ("review_branch", "review_branch.py"),
        ("fix_lint", "tools"),
    ],
)
def test_upstream_tool_looks_for_its_script_under_the_mod_root(
    shared_server, shared_fake_mod_root, name, missing
):
    error = _call(shared_server, name, TOOL_CALLS[name][0])["error"]

    assert shared_fake_mod_root.name in error
    assert missing in error


def test_check_equipment_variant_reads_the_mod_helper_and_hulls(server, fake_mod_root):
    validation = fake_mod_root / "tools" / "validation"
    (validation / "equipment_module_slots.py").write_text(
        """
class Finding:
    line = 4
    kind = "unknown_slot"
    message = "unused"
    hull = "test_hull"


from typing import NamedTuple


class CreatedVariants(NamedTuple):
    text: str
    spans: list[tuple[int, int]]


def build_equipment_index(units_dir):
    return object()


def created_variant_spans(content):
    return CreatedVariants(content, [])


def check_created_variants(variants, index):
    return []
""",
        encoding="utf-8",
    )
    equipment = fake_mod_root / "common" / "units" / "equipment"
    equipment.mkdir(parents=True)
    (equipment / "hulls.txt").write_text("test_hull = {}\n", encoding="utf-8")

    payload = _call(
        server,
        "check_equipment_variant",
        {"text": "create_equipment_variant = { type = test_hull modules = {} }"},
    )

    assert payload["ok"] is True
    assert payload["valid"] is True
    assert payload["issues"] == []


@pytest.mark.parametrize(
    ("name", "arguments", "error"),
    [
        (
            "generate_event",
            {"namespace": "tst", "number": 1, "kind": "bogus_event"},
            "Unsupported event kind: bogus_event",
        ),
        ("generate_focus", {"id": "bad id", "tag": "TST"}, "id must be a plain identifier"),
        ("generate_loc_stub", {"keys": [], "lang": "english"}, "lang must be a language header"),
    ],
)
def test_generator_input_errors_reach_the_caller(server, name, arguments, error):
    payload = _call(server, name, arguments)

    assert payload["ok"] is False
    assert error in payload["error"]


def test_generator_errors_stay_short_when_they_quote_huge_input(server):
    payload = _call(server, "generate_focus", {"id": "a b" * 60_000, "tag": "TST"})

    assert payload["error"].startswith("id must be a plain identifier")
    assert len(payload["error"]) <= 500


def test_generator_success_reports_ok(server):
    payload = _call(server, "generate_gfx_entry", {"name": "GFX_x", "texturefile": "gfx/x.dds"})

    assert payload["ok"] is True
    assert payload["txt"].startswith("\tspriteType = {")


def test_generate_gfx_merge_reads_the_mod_textures_and_gfx_file(server, fake_mod_root):
    tex = fake_mod_root / "gfx" / "test"
    tex.mkdir(parents=True)
    for stem in ("one", "three"):
        (tex / f"{stem}.dds").write_bytes(b"x")

    payload = _call(
        server,
        "generate_gfx_merge",
        {
            "texture_dir": "gfx/test",
            "gfx_file": "interface/test_sprites.gfx",
            "prefix": "GFX_test_sprite_",
            "protected": ["GFX_test_tile"],
        },
    )

    assert payload["ok"] is True
    assert payload["new"] == ["GFX_test_sprite_three"]
    assert payload["orphaned"] == ["GFX_test_sprite_two"]
    assert 'name = "GFX_test_sprite_three"' in payload["txt"]
    assert payload["would_write"] is True


def test_fix_lint_runs_the_mod_fixers(fake_mod_root, cache_dir, server_factory):
    """fix_lint through MCPServer with upstream stand-ins planted in the mod root."""
    linting = fake_mod_root / "tools" / "linting"
    linting.mkdir(parents=True, exist_ok=True)
    (fake_mod_root / "tools" / "shared_utils.py").write_text(
        "def strip_inline_comment(line):\n    return line\n", encoding="utf-8"
    )
    (linting / "fix_styling.py").write_text(
        'def fix_line(line):\n    n = line.count("XX")\n    return line.replace("XX", "YY"), n\n',
        encoding="utf-8",
    )
    (linting / "fix_loc_yaml.py").write_text(
        "def check_line(line, line_num):\n    return []\ndef fix_line(line):\n    return line\n",
        encoding="utf-8",
    )
    (linting / "check_common_mistakes.py").write_text(
        "def _find_focus_log_mismatches(lines):\n    return []\n"
        "def _find_decision_log_mismatches(lines):\n    return []\n",
        encoding="utf-8",
    )
    srv = server_factory(in_process_settings(fake_mod_root, cache_dir))

    payload = _call(srv, "fix_lint", {"fixer": "styling", "content": "a XX b\n"})

    assert payload["ok"] is True
    assert payload["changed"] is True
    assert payload["txt"] == "a YY b\n"


def test_lint_and_validate_serialize_shared_runner(server, monkeypatch):
    """The two worker-thread handlers share a ValidatorRunner and must not race it."""
    state_lock = threading.Lock()
    active = 0
    peak_active = 0

    def track_runner_access(*args, **kwargs):
        nonlocal active, peak_active
        with state_lock:
            active += 1
            peak_active = max(peak_active, active)
        time.sleep(0.05)
        with state_lock:
            active -= 1
        return {"ok": True}

    monkeypatch.setattr("md_mcp.server.validate_tool", track_runner_access)
    monkeypatch.setattr("md_mcp.server.lint_tool", track_runner_access)

    async def call_both():
        return await asyncio.gather(
            server.call_tool("validate", {}),
            server.call_tool("lint", {}),
        )

    results = asyncio.run(call_both())

    assert all(result and result.content[0].type == "text" for result in results)
    assert peak_active == 1


@pytest.mark.parametrize(
    ("tool", "implementation", "arguments"),
    [
        ("event_load", "event_load_tool", {}),
        ("save_structure", "run_output_tool", {"path": "test.hoi4"}),
        ("ai_path_report", "ai_path_report_tool", {"tag": "USA"}),
        ("focus_reward_audit", "focus_reward_audit_tool", {"tag": "USA"}),
        ("changelog_preflight", "changelog_preflight", {}),
    ],
)
def test_slow_tool_runs_off_the_event_loop(server, monkeypatch, tool, implementation, arguments):
    def slow_tool(*args, **kwargs):
        time.sleep(0.15)
        return {"ok": True}

    monkeypatch.setattr(f"md_mcp.server.{implementation}", slow_tool)

    async def go():
        task = asyncio.create_task(server.call_tool(tool, arguments))
        await asyncio.sleep(0.02)
        still_running = not task.done()
        await task
        return still_running

    assert asyncio.run(go()) is True


def test_event_load_forwards_its_defaults_in_order(server, monkeypatch):
    monkeypatch.setattr(
        "md_mcp.server.event_load_tool",
        lambda *args, **kwargs: {"ok": True, "window": args[2]},
    )

    assert _call(server, "event_load", {}) == {"ok": True, "window": 45}


def test_summarize_game_log_forwards_every_option(
    fake_mod_root, cache_dir, tmp_path, server_factory, monkeypatch
):
    server = server_factory(Settings(fake_mod_root, None, cache_dir, uploads_dir=tmp_path))
    observed: dict[str, Any] = {}

    def fake_summary(mod_root, path, **kwargs):
        observed.update({"mod_root": mod_root, "path": path, **kwargs})
        return {"ok": True, "path": path, "offset": kwargs["offset"]}

    monkeypatch.setattr("md_mcp.server.game_log_summary_tool", fake_summary)
    arguments = {
        "path": "/tmp/session.log",
        "top": 4,
        "limit": 2,
        "offset": 1,
        "countries": ["Brazil"],
        "since": "2001.1.1",
        "until": "2002.1.1",
    }

    payload = _call(server, "summarize_game_log", arguments)

    assert payload == {"ok": True, "path": "/tmp/session.log", "offset": 1}
    assert observed["uploads_dir"] == tmp_path
    assert {key: observed[key] for key in arguments} == arguments


def test_registry_content_tools_share_their_indexes(server, fake_mod_root):
    org = "common/military_industrial_organization/organizations/MD_TST_organizations.txt"
    strategy = "common/ai_strategy/TST.txt"
    gui = "common/scripted_guis/99_TST_scripted_guis.txt"
    category = "common/decisions/categories/test.txt"
    event = "events/refs.txt"
    files = {
        org: "local_org = { include = missing_template }\nTST_factory = { }",
        strategy: "local_plan = { enable = { always = yes } }",
        "common/ai_strategy/shared.txt": "shared_plan = { allowed = { original_tag = TST } }",
        "common/scripted_guis/zz.txt": "scripted_gui = { OTHER_panel = { } }",
        gui: 'scripted_gui = { local_panel = { window_name = "window" } }',
        category: "TST_category = { icon = test_icon scripted_gui = local_panel }",
        event: """mio:TST_factory = { }
            design_team = mio:missing_team
            is_military_industrial_organization = local_org
            has_military_industrial_organization = absent
            has_military_industrial_organization = var:org
            include = unrelated
            ai_strategy = local_plan
            ai_strategy = { type = role_ratio id = not_a_strategy }
            has_ai_strategy = missing_plan
            scripted_gui = missing_panel
        """,
    }
    for path, text in files.items():
        write_stepped(fake_mod_root / path, text, 1)

    manifest = _call(server, "list_country_content", {"tag": "TST", "include": ["*"]})
    assert manifest["mios"] == ["TST_factory", "local_org"]
    assert manifest["mio_files"] == [org]
    assert manifest["ai_strategies"] == ["local_plan", "shared_plan"]
    assert manifest["ai_strategy_files"] == [strategy, "common/ai_strategy/shared.txt"]
    assert manifest["scripted_guis"] == ["local_panel"]
    assert manifest["scripted_gui_files"] == [gui]
    page = _call(server, "find_mios", {"limit": 1, "offset": 0})
    assert page["total"] == 2 and page["truncated"]
    assert page["matches"][0] == {"id": "TST_factory", "file": org, "line": 2, "kind": "mio"}
    assert _call(server, "resolve_mio", {"mio_id": "TST_factory"})["file"] == org
    assert _call(server, "resolve_ai_strategy", {"strategy_id": "local_plan"})["file"] == strategy
    panel = _call(server, "resolve_scripted_gui", {"gui_id": "local_panel"})
    assert panel["window_name"] == "window"
    cat = _call(server, "resolve_decision_category", {"category_id": "TST_category"})
    assert cat["parsed"]["icon"] == "test_icon"
    audit = _call(
        server,
        "check_refs",
        {"files": list(files), "kinds": ["mio", "ai_strategy", "scripted_gui"]},
    )
    assert audit["counts"]["mio"] == {"checked": 5, "unresolved": 3}
    assert [(ref["kind"], ref["ref"]) for ref in audit["unresolved"]] == [
        ("ai_strategy", "missing_plan"),
        ("mio", "absent"),
        ("mio", "missing_team"),
        ("mio", "missing_template"),
        ("scripted_gui", "missing_panel"),
    ]
    for kind, target, path in (
        ("scripted_gui", "local_panel", category),
        ("ai_strategy", "local_plan", event),
    ):
        refs = _call(server, "find_references", {"kind": kind, "target": target})
        assert [match["file"] for match in refs["matches"]] == [path]


def test_definition_finder_refuses_a_client_kind_override(server):
    with pytest.raises(ToolError, match="find_characters does not take 'kind'"):
        _call(server, "find_characters", {"kind": "trait", "query": "test"})

    payload = _call(server, "find_characters", {"query": "test"})
    assert payload["total"] == 1
    assert payload["matches"][0]["kind"] == "character"


@pytest.mark.parametrize(
    ("name", "arguments", "unknown"),
    [
        ("check_encoding", {"paths": ["x.txt"]}, "'paths'"),
        (
            "calculate_days",
            {"year": 2001, "month": 1, "day": 1, "days": 3, "dat": 1},
            "'dat', 'days'",
        ),
    ],
)
def test_unknown_arguments_are_refused_with_the_tool_parameters(server, name, arguments, unknown):
    with pytest.raises(ToolError) as raised:
        _call(server, name, arguments)

    assert f"{name} does not take {unknown}. Its parameters: " in str(raised.value)


def test_resolve_sprite_falls_back_to_the_committed_manifest(
    fake_mod_root, cache_dir, server_factory, monkeypatch
):
    """A no-install server loads the manifest on demand, not during registration."""
    (fake_mod_root / "tools" / "validation" / "vanilla_sprites.txt").write_text(
        "GFX_vanilla_only\n", encoding="utf-8"
    )
    with monkeypatch.context() as patch:
        patch.setattr(
            server_module, "load_sprite_manifest", lambda root: pytest.fail("eager manifest read")
        )
        srv = server_factory(in_process_settings(fake_mod_root, cache_dir))

    payload = _call(srv, "resolve_sprite", {"name": "GFX_vanilla_only"})

    assert payload["ok"] is True
    assert payload["source"] == "vanilla_manifest"


def test_review_branch_forwards_submod_root(fake_mod_root, cache_dir, tmp_path, server_factory):
    submod = tmp_path / "Overlay"
    submod.mkdir()
    srv = server_factory(_overlay_settings(fake_mod_root, cache_dir, submod))

    payload = _call(srv, "review_branch", {"base": "main"})

    # review_branch.py doesn't exist in the fake mod; the error must still shape
    # a valid payload, proving the tool wired submod_root through.
    assert payload["ok"] is False
    assert "review_branch.py not found" in payload["error"]


def test_focus_layout_tool_resolves_cross_file_shared_import(
    fake_mod_root, cache_dir, server_factory
):
    focus_dir = fake_mod_root / "common" / "national_focus"
    focus_dir.mkdir(parents=True, exist_ok=True)
    (focus_dir / "00_cross_file_shared.txt").write_text(
        "shared_focus = { id = TST_imported x = 3 y = 1 }\n",
        encoding="utf-8",
    )
    (focus_dir / "TST_cross_file_consumer.txt").write_text(
        """focus_tree = {
    id = TST_cross_file_tree
    shared_focus = TST_imported
    focus = { id = TST_consumer x = 1 y = 0 relative_position_id = TST_imported }
}
""",
        encoding="utf-8",
    )
    srv = server_factory(in_process_settings(fake_mod_root, cache_dir))

    result = _call(
        srv,
        "focus_layout",
        {"file": "common/national_focus/TST_cross_file_consumer.txt", "include_positions": True},
    )

    by_id = {position["id"]: position for position in result["positions"]}
    assert result["focus_count"] == 2
    assert by_id["TST_imported"]["file"] == "common/national_focus/00_cross_file_shared.txt"
    assert by_id["TST_consumer"]["x"] == 4


def test_analysis_tools_forward_submod_root(fake_mod_root, cache_dir, tmp_path, server_factory):
    submod_root = tmp_path / "overlay"
    focus = submod_root / "common/national_focus/OVR_overlay_only.txt"
    focus.parent.mkdir(parents=True)
    focus.write_text(
        """focus_tree = {
    focus = {
        id = OVR_overlay_only
        x = 15
        y = 2
        completion_reward = { country_event = OverlayMissing.1 }
    }
}
""",
        encoding="utf-8",
    )
    srv = server_factory(_overlay_settings(fake_mod_root, cache_dir, submod_root))

    layout = _call(srv, "focus_layout", {"tag": "OVR", "include_positions": True})
    refs = _call(srv, "check_refs", {"tag": "OVR", "kinds": ["event"]})

    assert layout["focus_count"] == 1
    assert layout["positions"] == [
        {
            "id": "OVR_overlay_only",
            "x": 15,
            "y": 2,
            "relative_to": None,
            "tree": "tree at line 1",
            "tree_line": 1,
            "file": "common/national_focus/OVR_overlay_only.txt",
            "line": 2,
            "dynamic": False,
        }
    ]
    assert refs["files_scanned"] == 1
    assert {entry["ref"] for entry in refs["unresolved"]} == {"OverlayMissing.1"}


def test_focus_overlap_runs_off_loop_and_forwards_scenario(server, monkeypatch):
    import threading

    started = threading.Event()
    release = threading.Event()
    observed: dict[str, Any] = {}

    def slow_report(mod_root, file, tag, **kwargs):
        observed.update(mod_root=mod_root, file=file, tag=tag, **kwargs)
        started.set()
        assert release.wait(5)
        return {"ok": True, "file": file, "tag": tag}

    monkeypatch.setattr("md_mcp.server.focus_overlap_scenarios_tool", slow_report)

    async def exercise():
        slow = asyncio.create_task(
            server.call_tool(
                "focus_overlap_scenarios",
                {
                    "file": "common/national_focus/test.txt",
                    "tag": "TST",
                    "completed": ["TST_root"],
                    "date": "2001.1.1",
                    "include_positions": True,
                    "limit": 7,
                    "offset": 2,
                },
            )
        )
        try:
            assert await asyncio.to_thread(started.wait, 5)
            fast = await asyncio.wait_for(
                server.call_tool("calculate_days", {"year": 2000, "month": 1, "day": 1}),
                timeout=2,
            )
            assert tool_payload(fast) == {"ok": True, "days": 0}
            assert not slow.done()
        finally:
            release.set()
        result = await slow
        assert tool_payload(result) == {
            "ok": True,
            "file": "common/national_focus/test.txt",
            "tag": "TST",
        }

    asyncio.run(exercise())
    assert observed["tag"] == "TST"
    assert observed["completed"] == ["TST_root"]
    assert observed["date"] == "2001.1.1"
    assert observed["limit"] == 7 and observed["offset"] == 2
