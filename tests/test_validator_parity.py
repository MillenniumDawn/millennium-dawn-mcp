"""Check explicit file scope against a cold full run of the mod's validators."""

import json
from collections import Counter
from pathlib import Path

import pytest

from md_mcp.validators import ValidatorRunner
from md_mcp.validators.attribution import BARE_NAME_FOLDERS, IssueAttributor
from tests.support.real_mod import script_file

pytestmark = pytest.mark.integration
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _cold_validators(monkeypatch):
    monkeypatch.setenv("MD_NO_CACHE", "1")
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")


def _compare_scope(root: Path, validator: str, target: str) -> list[dict]:
    assert (root / target).is_file(), target
    runner = ValidatorRunner(root, mode="isolated")
    scoped = runner.run(validator, files=[target])
    assert scoped["ok"], scoped
    assert scoped.get("scoped") is True
    full = runner.run(validator)
    assert full["ok"], full

    attributor = IssueAttributor(root)
    expected = []
    unattributed = 0
    for issue in full["issues"]:
        paths = attributor.files(issue, BARE_NAME_FOLDERS.get(validator, ()), [target])
        if target in paths:
            expected.append(dict(issue, file=paths[0]))
        elif not paths:
            unattributed += 1
    # Fileless warnings such as orphaned tooltips never reach the filtered list.
    assert scoped.get("unattributed", 0) <= unattributed
    # Pool order can vary. Duplicate findings still count.
    assert Counter(json.dumps(i, sort_keys=True) for i in scoped["issues"]) == Counter(
        json.dumps(i, sort_keys=True) for i in expected
    )
    return expected


@pytest.mark.parametrize(
    ("validator", "preferred"),
    [
        ("events", "events/Algeria.txt"),
        ("focus_tree", "common/national_focus/05_algeria.txt"),
        ("localisation", "localisation/english/MD_focus_ALG_l_english.yml"),
    ],
)
def test_real_mod_scope_matches_full_run(real_mod_root, validator, preferred):
    _compare_scope(real_mod_root, validator, script_file(real_mod_root, preferred))


@pytest.mark.parametrize(
    ("validator", "target", "category", "missing"),
    [
        ("events", "events/test.txt", "unreferenced-triggered-only", "Testns.1"),
        ("focus_tree", "common/national_focus/test.txt", "missing-prerequisite", "TST_absent"),
        (
            "localisation",
            "localisation/english/test_l_english.yml",
            "loc-unwritten-variable",
            "missing_variable",
        ),
        ("events", "events/repeated.txt", "namespace-mismatch", "Absentns.1"),
        ("events", "events/repeated.txt", "duplicate-event-id", "Testns.2"),
        (
            "cosmetic_tags",
            "common/decisions/TST_decisions.txt",
            "missing-cosmetic-tag",
            "TST_tag_absent",
        ),
        (
            "cosmetic_tags",
            "common/decisions/TST_decisions.txt",
            "unused-cosmetic-tag",
            "TST_tag_unread",
        ),
        ("variables", "common/decisions/TST_decisions.txt", "clamp-range-conflict", "TST_clamped"),
        ("variables", "common/decisions/TST_decisions.txt", "variables", "TST_flag_unread"),
        (
            "building_guards",
            "history/countries/TST - Test.txt",
            "reactor-owner-without-nuclear-status",
            "TST_nuclear",
        ),
    ],
)
def test_scope_keeps_cross_file_findings(
    real_mod_root, tmp_path, validator, target, category, missing
):
    # A clean checkout alone cannot detect a check that stops running.
    (tmp_path / "tools").symlink_to(real_mod_root / "tools", target_is_directory=True)
    (tmp_path / "validation_config.json").symlink_to(real_mod_root / "validation_config.json")
    inputs = {
        "events/test.txt": (FIXTURES / "events_minimal.txt").read_text(encoding="utf-8")
        + "\ncountry_event = {\n id = Testns.2\n is_triggered_only = yes\n}\n",
        "events/repeated.txt": (
            "country_event = {\n id = Testns.2\n is_triggered_only = yes\n}\n"
            "country_event = {\n id = Absentns.1\n is_triggered_only = yes\n}\n"
        ),
        "common/national_focus/test.txt": (
            "focus_tree = {\n id = other_tree\n focus = {\n  id = TST_branch\n"
            "  prerequisite = { focus = TST_root }\n"
            "  prerequisite = { focus = TST_absent }\n }\n}\n"
        ),
        "common/national_focus/other.txt": (FIXTURES / "focus_minimal.txt").read_text(
            encoding="utf-8"
        ),
        "localisation/english/test_l_english.yml": (
            '\ufeffl_english:\n TST_title:0 "[?known_variable] [?missing_variable]"\n'
            ' TST_used_tt:0 "Used from a script outside the scope."\n'
            ' TST_timer:0 "[?TST_flag_with_timer:days_left] days left"\n'
        ),
        "common/decisions/TST_decisions.txt": (
            "TST_category = {\n TST_decision = {\n"
            "  visible = {\n   has_cosmetic_tag = TST_tag_set_elsewhere\n"
            "   has_cosmetic_tag = TST_tag_absent\n  }\n"
            "  available = { check_variable = { TST_clamped > 50 } }\n"
            "  complete_effect = {\n   set_cosmetic_tag = TST_tag_read_elsewhere\n"
            "   set_cosmetic_tag = TST_tag_unread\n   set_country_flag = TST_flag_with_timer\n"
            "   set_country_flag = TST_flag_unread\n  }\n }\n}\n"
        ),
        "common/scripted_effects/other.txt": (
            "effect = {\n set_variable = { known_variable = 1 }\n"
            " custom_effect_tooltip = TST_used_tt\n country_event = Testns.2\n"
            " if = {\n  limit = { has_cosmetic_tag = TST_tag_read_elsewhere }\n"
            "  set_cosmetic_tag = TST_tag_set_elsewhere\n }\n"
            " set_variable = { TST_clamped = 1 }\n"
            " clamp_variable = { var = TST_clamped min = 0 max = 10 }\n}\n"
        ),
        "common/ideas/other.txt": "ideas = {\n nuclear_status = {\n  TST_nuclear = {\n  }\n }\n}\n",
        "history/states/1-Test.txt": (
            "state = {\n id = 1\n history = {\n  owner = TST\n"
            "  buildings = { nuclear_reactor = 1 }\n }\n}\n"
        ),
        "history/countries/TST - Test.txt": "capital = 1\n",
    }
    for name, source in inputs.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    expected = _compare_scope(tmp_path, validator, target)
    messages = [i["message"] for i in expected if i["category"] == category]
    assert len(messages) == 1 and missing in messages[0], expected


@pytest.mark.parametrize(
    ("validator", "category", "target", "source"),
    [
        (
            "events",
            "event-option-log-id",
            "events/Testland.txt",
            "country_event = {\n\tid = tst.1\n\toption = {\n\t\tname = tst.1.a\n"
            '\t\tlog = "[GetDateText]: [This.GetTag]: tst.2.a executed"\n'
            "\t\tadd_stability = 0.1\n\t}\n}\n",
        ),
        (
            "decisions",
            "Decision AI factor issues",
            "common/decisions/Testland.txt",
            "TST_category = {\n\tTST_decision = {\n\t\tcost = 10\n\t}\n}\n",
        ),
        (
            "ideas",
            "undefined-idea-ref",
            "events/Testland.txt",
            "country_event = {\n\tid = tst.1\n\timmediate = { add_ideas = TST_missing }\n}\n",
        ),
    ],
)
def test_a_finding_survives_another_file_of_the_same_name(
    real_mod_root, tmp_path, validator, category, target, source
):
    (tmp_path / "tools").symlink_to(real_mod_root / "tools", target_is_directory=True)
    (tmp_path / "validation_config.json").symlink_to(real_mod_root / "validation_config.json")
    for path, text in ((target, source), ("common/countries/Testland.txt", "color = { 1 2 3 }\n")):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")

    found = [i["category"] for i in _compare_scope(tmp_path, validator, target)]
    assert category in found, found


@pytest.mark.parametrize(
    ("validator", "category", "name", "source"),
    [
        (
            "focus_tree",
            "duplicate-focus-id",
            "common/national_focus/{}.txt",
            "focus_tree = {{\n id = {}_tree\n focus = {{\n  id = TST_twice\n }}\n}}\n",
        ),
        (
            "gfx_references",
            "duplicate-sprite",
            "interface/{}.gfx",
            'spriteTypes = {{\n spriteType = {{\n  name = "GFX_twice"\n'
            '  texturefile = "gfx/{}.dds"\n }}\n}}\n',
        ),
    ],
)
def test_a_duplicate_shows_up_for_each_of_its_files(
    real_mod_root, tmp_path, validator, category, name, source
):
    (tmp_path / "tools").symlink_to(real_mod_root / "tools", target_is_directory=True)
    (tmp_path / "validation_config.json").symlink_to(real_mod_root / "validation_config.json")
    targets = [name.format(stem) for stem in ("first", "new file")]
    for target, stem in zip(targets, ("first", "second"), strict=True):
        path = tmp_path / target
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source.format(stem), encoding="utf-8")

    for target in targets:
        found = [i["category"] for i in _compare_scope(tmp_path, validator, target)]
        assert found.count(category) == 1, (target, found)
