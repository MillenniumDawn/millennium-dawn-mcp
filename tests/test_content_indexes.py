from __future__ import annotations

import logging
from pathlib import PurePosixPath, PureWindowsPath

import pytest

from md_mcp.indexes import OnActionIndex
from md_mcp.indexes.definitions import (
    parse_country_history_file,
    parse_dynamic_modifier_file,
    parse_modifier_definition_file,
    parse_on_action_file,
    parse_technology_file,
    parse_unit_history_file,
)
from md_mcp.tools.resolver_tools import resolve_on_action_content_tool


def test_common_content_indexes_extract_named_blocks(tmp_path):
    cases = [
        (
            "on_actions.txt",
            "on_actions = { tick = { effect = { } } }",
            parse_on_action_file,
            "tick",
            "on_action",
        ),
        (
            "tech.txt",
            "technologies = { radio = { cost = 1 } }",
            parse_technology_file,
            "radio",
            "technology",
        ),
        (
            "dynamic.txt",
            "inflation_modifier = { icon = 1 }",
            parse_dynamic_modifier_file,
            "inflation_modifier",
            "dynamic_modifier",
        ),
        (
            "modifier.txt",
            "stability_factor = { add = 0.1 }",
            parse_modifier_definition_file,
            "stability_factor",
            "modifier_definition",
        ),
    ]
    for filename, content, parser, record_id, kind in cases:
        path = tmp_path / filename
        path.write_text(content, encoding="utf-8")
        result = parser(str(path), f"common/{filename}")
        assert result.records == [
            {"id": record_id, "kind": kind, "file": f"common/{filename}", "line": 1}
        ]


@pytest.mark.parametrize("path_type", [PurePosixPath, PureWindowsPath])
def test_history_indexes_keep_country_and_template_identity(tmp_path, path_type):
    country = tmp_path / "TST - Testland.txt"
    country.write_text("capital = 1\n", encoding="utf-8")
    country_rel = str(path_type("history/countries", country.name))
    result = parse_country_history_file(str(country), country_rel)
    assert result.records is not None
    assert result.records[0]["file"] == country_rel
    assert result.records[0]["tag"] == "TST"
    assert result.records[0]["id"] == "TST"

    units = tmp_path / "TST_2000.txt"
    units.write_text(
        'division_template = {\n name = "Infantry"\n}\nunits = { division = { name = "Army" } }',
        encoding="utf-8",
    )
    unit_rel = str(path_type("history/units", units.name))
    result = parse_unit_history_file(str(units), unit_rel)
    assert result.records is not None
    assert all(record["file"] == unit_rel for record in result.records)
    assert [(record["kind"], record["id"]) for record in result.records] == [
        ("division_template", "TST_2000:Infantry"),
        ("oob", "TST_2000"),
    ]

    templates_only = tmp_path / "TST_templates_only.txt"
    templates_only.write_text('division_template = { name = "Reserve" }', encoding="utf-8")
    result = parse_unit_history_file(str(templates_only), "history/units/TST_templates_only.txt")
    assert result.records is not None
    assert {record["kind"] for record in result.records} == {"division_template", "oob"}


def test_on_action_resolver_returns_all_additive_hook_sources(tmp_path, caplog):
    root = tmp_path / "mod"
    actions = root / "common/on_actions"
    actions.mkdir(parents=True)
    (actions / "a.txt").write_text("on_actions = { on_daily = { } }", encoding="utf-8")
    (actions / "b.txt").write_text("on_actions = { on_daily = { } }", encoding="utf-8")
    index = OnActionIndex(root, tmp_path / "cache", None)

    with caplog.at_level(logging.WARNING):
        result = resolve_on_action_content_tool("on_daily", index)

    assert result["ok"] is True
    assert result["sources_total"] == 2
    assert not any(key.startswith("also_defined_in") for key in result)
    assert [source["file"] for source in result["sources"]] == [
        "common/on_actions/a.txt",
        "common/on_actions/b.txt",
    ]
    # Additive hooks are not shadowed, so loading them is not a warning.
    assert not [r for r in caplog.records if "Duplicate key" in r.getMessage()]
