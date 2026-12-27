"""Tests for the interactive equipment-variant compatibility tool."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from md_mcp.tools.equipment_variant_tools import (
    EquipmentVariantChecker,
    check_equipment_variant_tool,
)
from md_mcp.util.response import BUDGET_BYTES
from tests.support.mcp_protocol import mcp_result_size

_HELPER = """
from dataclasses import dataclass
from typing import NamedTuple

builds = 0

@dataclass
class Finding:
    line: int
    kind: str
    message: str
    hull: str


def build_equipment_index(units_dir):
    global builds
    builds += 1
    return object()


class CreatedVariants(NamedTuple):
    text: str
    spans: list[tuple[int, int]]


def created_variant_spans(content):
    start = content.find("create_equipment_variant")
    return CreatedVariants(content, [(start, len(content))] if start >= 0 else [])


def check_created_variants(variants, index):
    content = variants.text
    if "oversized" in content:
        return [Finding(i, "unknown_slot", "x" * 200, "test_hull") for i in range(1_000)]
    if "bad_slot" in content:
        return [Finding(5, "unknown_slot", "bad_slot is not available", "test_hull")]
    return []
"""

_OLDER_HELPER = """
from dataclasses import dataclass

@dataclass
class Finding:
    line: int
    kind: str
    message: str
    hull: str

def build_equipment_index(units_dir):
    return object()

def check_created_variants(content, index):
    assert isinstance(content, str)
    if "bad_slot" in content:
        return [Finding(5, "unknown_slot", "bad_slot is not available", "test_hull")]
    return []
"""

_VALID = """create_equipment_variant = {
    type = test_hull
    modules = {
        valid_slot = valid_module
    }
}"""


def _install_helper(mod_root: Path) -> None:
    validation = mod_root / "tools" / "validation"
    validation.mkdir(parents=True, exist_ok=True)
    (validation / "equipment_module_slots.py").write_text(_HELPER, encoding="utf-8")
    equipment = mod_root / "common" / "units" / "equipment"
    equipment.mkdir(parents=True, exist_ok=True)
    (equipment / "hulls.txt").write_text("test_hull = {}\n", encoding="utf-8")


def test_check_equipment_variant_accepts_valid_variant(fake_mod_root):
    _install_helper(fake_mod_root)

    result = check_equipment_variant_tool(EquipmentVariantChecker(fake_mod_root), _VALID)

    assert result == {
        "ok": True,
        "valid": True,
        "issues_total": 0,
        "returned": 0,
        "truncated": False,
        "issues": [],
    }


def test_check_equipment_variant_supports_older_helper_contract(fake_mod_root):
    _install_helper(fake_mod_root)
    helper = fake_mod_root / "tools" / "validation" / "equipment_module_slots.py"
    helper.write_text(_OLDER_HELPER, encoding="utf-8")

    result = check_equipment_variant_tool(
        EquipmentVariantChecker(fake_mod_root), _VALID.replace("valid_slot", "bad_slot")
    )

    assert result["ok"] is True
    assert result["valid"] is False
    assert result["issues"] == [
        {
            "line": 5,
            "severity": "error",
            "kind": "unknown_slot",
            "message": "bad_slot is not available",
            "hull": "test_hull",
        }
    ]


def test_check_equipment_variant_returns_structured_compatibility_issue(fake_mod_root):
    _install_helper(fake_mod_root)
    text = _VALID.replace("valid_slot", "bad_slot")

    result = check_equipment_variant_tool(EquipmentVariantChecker(fake_mod_root), text)

    assert result["ok"] is True
    assert result["valid"] is False
    assert result["issues_total"] == 1
    assert result["issues"] == [
        {
            "line": 5,
            "severity": "error",
            "kind": "unknown_slot",
            "message": "bad_slot is not available",
            "hull": "test_hull",
        }
    ]


def test_check_equipment_variant_rejects_invalid_or_ambiguous_input(fake_mod_root):
    _install_helper(fake_mod_root)
    checker = EquipmentVariantChecker(fake_mod_root)

    malformed = check_equipment_variant_tool(checker, "create_equipment_variant = {{{")
    missing = check_equipment_variant_tool(checker, "focus = { id = TST_focus }")
    multiple = check_equipment_variant_tool(checker, f"{_VALID}\n{_VALID}")
    wrong_operator = check_equipment_variant_tool(checker, _VALID.replace("type =", "type !="))
    wrong_modules_operator = check_equipment_variant_tool(
        checker, _VALID.replace("modules =", "modules !=")
    )

    assert malformed["ok"] is False
    assert malformed["error"].startswith("Invalid paradox script:")
    assert missing == {
        "ok": False,
        "error": "Input must contain one create_equipment_variant = { ... } block.",
    }
    assert multiple == {
        "ok": False,
        "error": "Input must contain exactly one create_equipment_variant block.",
        "variants_found": 2,
    }
    assert wrong_operator == {
        "ok": False,
        "error": "create_equipment_variant requires a scalar type.",
    }
    assert wrong_modules_operator == {
        "ok": False,
        "error": "create_equipment_variant requires a modules block.",
    }


def test_check_equipment_variant_finds_a_variant_nested_in_another_block(fake_mod_root):
    _install_helper(fake_mod_root)

    result = check_equipment_variant_tool(
        EquipmentVariantChecker(fake_mod_root), f"if = {{\n{_VALID}\n}}"
    )

    assert result["ok"] is True
    assert result["valid"] is True


def test_check_equipment_variant_reports_a_limit_it_cannot_read(fake_mod_root):
    _install_helper(fake_mod_root)

    result = check_equipment_variant_tool(
        EquipmentVariantChecker(fake_mod_root), _VALID, limit="many"
    )

    assert result == {"ok": False, "error": "limit must be an integer, got 'many'"}


def test_check_equipment_variant_reports_what_the_mod_is_missing(fake_mod_root):
    checker = EquipmentVariantChecker(fake_mod_root)
    helper = fake_mod_root / "tools" / "validation" / "equipment_module_slots.py"

    no_helper = check_equipment_variant_tool(checker, _VALID)
    helper.write_text("def broken(:\n", encoding="utf-8")
    broken_helper = check_equipment_variant_tool(checker, _VALID)
    helper.write_text(_HELPER, encoding="utf-8")
    no_equipment = check_equipment_variant_tool(checker, _VALID)

    prefix = "Equipment variant check failed: "
    assert no_helper["ok"] is False
    assert no_helper["error"].startswith(prefix + "Missing equipment compatibility helper")
    assert broken_helper["ok"] is False
    assert broken_helper["error"].startswith(prefix)
    assert no_equipment["ok"] is False
    assert no_equipment["error"].startswith(prefix + "Missing equipment directory")


_VARIANT = re.compile(r"^(\t*)create_equipment_variant = \{\n.*?^\1\}", re.M | re.S)


@pytest.mark.integration
def test_check_equipment_variant_uses_current_mod_rules(real_mod_root):
    checker = EquipmentVariantChecker(real_mod_root)
    # Any variant the mod ships with a module block and no findings will do.
    for path in sorted((real_mod_root / "history" / "countries").glob("*.txt")):
        text = path.read_text(encoding="utf-8-sig")
        for match in _VARIANT.finditer(text):
            valid = match.group()
            if "modules = {\n" not in valid:
                continue
            clean = check_equipment_variant_tool(checker, valid)
            assert clean["ok"] is True, clean
            if clean["valid"]:
                break
        else:
            continue
        break
    else:
        pytest.fail("the mod's own rules reject every variant in history/countries")

    assert clean["issues"] == []
    invalid = check_equipment_variant_tool(
        checker,
        valid.replace("modules = {\n", "modules = {\nmissing_slot = missing_module\n", 1),
    )
    assert invalid["ok"] is True
    assert invalid["valid"] is False
    assert any(
        issue["severity"] == "error" and "missing_slot" in issue["message"]
        for issue in invalid["issues"]
    ), invalid["issues"]


def test_check_equipment_variant_paginates_and_refreshes_cached_sources(fake_mod_root):
    _install_helper(fake_mod_root)
    checker = EquipmentVariantChecker(fake_mod_root)
    text = _VALID.replace("valid_slot", "bad_slot")

    first = check_equipment_variant_tool(checker, text, limit=0)
    second = check_equipment_variant_tool(checker, text, limit=1)
    equipment = fake_mod_root / "common" / "units" / "equipment" / "hulls.txt"
    equipment.write_text("test_hull = {}\nsecond_hull = {}\n", encoding="utf-8")
    third = check_equipment_variant_tool(checker, text)

    assert first["returned"] == 0
    assert first["truncated"] is True
    assert second["returned"] == 1
    assert checker._module is not None
    assert checker._module.builds == 2
    assert third["ok"] is True

    original_module = checker._module
    helper = fake_mod_root / "tools" / "validation" / "equipment_module_slots.py"
    helper.write_text(f"{_HELPER}\n", encoding="utf-8")
    fourth = check_equipment_variant_tool(checker, text)

    assert checker._module is not original_module
    assert checker._module.builds == 1
    assert fourth["ok"] is True


def test_check_equipment_variant_budget_guard_drops_oversized_issues(fake_mod_root):
    _install_helper(fake_mod_root)
    text = _VALID.replace("valid_slot", "oversized")

    result = check_equipment_variant_tool(EquipmentVariantChecker(fake_mod_root), text, limit=1_000)

    assert result["ok"] is True
    assert result["valid"] is False
    assert result["issues_total"] == result["issues_dropped"] == 1_000
    assert result["returned"] == 0
    assert result["truncated"] is True
    assert result["size_truncated"] is True
    assert "issues" not in result
    assert mcp_result_size(result) <= BUDGET_BYTES
