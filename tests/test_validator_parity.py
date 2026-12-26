"""Check explicit file scope against a cold full run of the mod's validators."""

import json
from collections import Counter
from pathlib import Path

import pytest

from md_mcp.validators import ValidatorRunner
from md_mcp.validators.attribution import IssueAttributor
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
        path = attributor.resolve(issue)
        if path == target:
            expected.append(dict(issue, file=target))
        elif path is None:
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
        ),
        "common/scripted_effects/other.txt": (
            "effect = {\n set_variable = { known_variable = 1 }\n"
            " custom_effect_tooltip = TST_used_tt\n country_event = Testns.2\n}\n"
        ),
    }
    for name, source in inputs.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")

    expected = _compare_scope(tmp_path, validator, target)
    messages = [i["message"] for i in expected if i["category"] == category]
    assert len(messages) == 1 and missing in messages[0], expected
