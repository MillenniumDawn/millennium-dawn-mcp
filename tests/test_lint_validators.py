"""Tests for the lint -> validator bridge (`validators=` param on lint_tool)."""

from __future__ import annotations

import json
import sys
import threading
import time as clock
from pathlib import Path

import pytest

from md_mcp.config import Settings
from md_mcp.tools import lint_validators, linting_tools
from md_mcp.tools.lint_validators import (
    SCAN_PREFIXES,
    UNATTRIBUTED_SAMPLE,
    VALIDATOR_AUTO_MAP,
    _upstream_args,
    run_validators_for_lint,
    select_validators,
)
from md_mcp.tools.linting_tools import lint_tool
from md_mcp.tools.validation_tools import validate_tool
from md_mcp.util.response import BUDGET_BYTES
from md_mcp.validators import (
    SLOW_VALIDATORS,
    ValidatorInfo,
    ValidatorRunner,
    available_validators,
)
from md_mcp.validators import attribution as attribution_module
from md_mcp.validators import runner as runner_module
from tests.support.mod import git, init_repo
from tests.support.real_mod import note_drift
from tests.support.upstream import ISSUE_CLASS, plant_validator, seed_all_scripts

_ALL_NAMES = sorted(
    {v for _, vals in VALIDATOR_AUTO_MAP for v in vals}
    | {
        "common_mistakes",
        "cosmetic_tags",
        "equipment_variants",
        "localisation",
        "set_variables",
        "style",
        "variables",
    }
    | set(SLOW_VALIDATORS)
)


class FakeRunner(ValidatorRunner):
    """Stands in for ValidatorRunner; records run() kwargs, returns canned results."""

    def __init__(
        self,
        results: dict | None = None,
        names: list | None = None,
        mod_root: Path | None = None,
        submod_root: Path | None = None,
    ):
        # The lint bridge resolves through the runner-owned attributor, so a
        # fake mirroring that contract must point at the real test tree.
        super().__init__(
            mod_root if mod_root is not None else Path("/nonexistent"), submod_root=submod_root
        )
        self.results = results or {}
        self.names = names if names is not None else _ALL_NAMES
        self.calls: list = []
        self.scope_calls: list = []

    def list(self):
        return [
            ValidatorInfo(name=n, module_name=f"validate_{n}", title=n, path=Path(f"/x/{n}.py"))
            for n in self.names
        ]

    def run(
        self,
        name,
        *,
        staged_only=False,
        files=None,
        post_filter=True,
        args=None,
    ):
        self.calls.append({"name": name, "staged_only": staged_only})
        call = {"name": name, "files": files, "post_filter": post_filter}
        if args:
            call["args"] = args
        self.scope_calls.append(call)
        if name in self.results:
            return self.results[name]
        return {"ok": True, "validator": name, "counts": {}, "issues": []}


@pytest.fixture
def mod_with_files(tmp_path):
    """Mod tree the attributor can resolve partial paths and message tokens against."""
    for rel in (
        "events/Algeria.txt",
        "events/Brazil.txt",
        "localisation/english/MD_focus_AST_l_english.yml",
    ):
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x\n", encoding="utf-8")
    return tmp_path


def _issue(file, message="bad", severity="warning", line=0, category="CAT"):
    return {
        "file": file,
        "message": message,
        "severity": severity,
        "line": line,
        "category": category,
    }


def _write_upstream_router(root: Path, *, group_body: str, batches_body: str | None = None):
    validation = root / "tools" / "validation"
    validation.mkdir(parents=True, exist_ok=True)
    if batches_body is None:
        batches_body = """
import sys

class Spec:
    def __init__(self, script, groups=(), args=()):
        self.script = script
        self.groups = groups
        self.args = args

ALL_SPECS = [
    Spec("tools/validation/validate_ideas.py", ("ideas",), ("--ideas",)),
    Spec("tools/validation/validate_events.py", ("events",), ("--events",)),
]
IMPACT_ONLY_SPECS = []
_IMPACT_EXCLUDED_SCRIPTS = ()
SEEN_TOOL_PATHS = None

def select_for_changed_files(paths):
    global SEEN_TOOL_PATHS
    SEEN_TOOL_PATHS = list(paths)
    print("tool router debug")
    print("tool router stderr", file=sys.stderr)
    return [Spec("tools/validation/validate_tool_check.py", (), ("--tool",))], []
"""
    (validation / "validator_batches.py").write_text(batches_body, encoding="utf-8")
    (validation / "change_groups.py").write_text(group_body, encoding="utf-8")


def _upstream_group_router(group: str) -> str:
    return f"""
import sys

SEEN_CONTENT_PATHS = None

def classify(paths):
    global SEEN_CONTENT_PATHS
    SEEN_CONTENT_PATHS = list(paths)
    print("content router debug")
    print("content router stderr", file=sys.stderr)
    return {{"{group}": any("{group}" in path for path in paths)}}
"""


def test_auto_router_mixes_tools_and_content_paths_without_protocol_output(tmp_path, capsys):
    _write_upstream_router(tmp_path, group_body=_upstream_group_router("ideas"))

    got = select_validators(
        ["common/ideas/example.txt", "tools/validation/check.py"],
        {"ideas", "tool_check"},
        tmp_path,
    )

    assert got == ["ideas", "tool_check"]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == ""
    routing = lint_validators._upstream_routing(str(tmp_path.resolve()))
    assert routing is not None
    assert routing[0].SEEN_TOOL_PATHS == ["tools/validation/check.py"]
    assert routing[1].SEEN_CONTENT_PATHS == ["common/ideas/example.txt"]


@pytest.mark.parametrize(
    "batches_body",
    [
        "def broken(:\n    pass\n",
        "class Spec: pass\nIMPACT_ONLY_SPECS = []\n_IMPACT_EXCLUDED_SCRIPTS = ()\n",
    ],
    ids=["syntax-error", "missing-routing-attributes"],
)
def test_auto_router_falls_back_when_upstream_import_or_attributes_break(tmp_path, batches_body):
    _write_upstream_router(
        tmp_path,
        group_body=_upstream_group_router("ideas"),
        batches_body=batches_body,
    )

    got = select_validators(["common/ideas/example.txt"], {"ideas"}, tmp_path)

    assert got == ["ideas"]


def test_auto_router_reloads_after_upstream_checkout_files_change(tmp_path):
    _write_upstream_router(tmp_path, group_body=_upstream_group_router("ideas"))
    available = {"ideas", "events"}
    paths = ["common/ideas/example.txt", "events/example.txt"]

    assert select_validators(paths, available, tmp_path) == ["ideas"]

    _write_upstream_router(tmp_path, group_body=_upstream_group_router("events"))

    assert select_validators(paths, available, tmp_path) == ["events"]


def test_overlapping_quiet_sections_restore_streams():
    original = (sys.stdout, sys.stderr)
    first_inside = threading.Event()
    second_inside = threading.Event()
    first_exited = threading.Event()

    def first():
        with lint_validators._quiet_upstream():
            first_inside.set()
            second_inside.wait(0.2)
        first_exited.set()

    def second():
        first_inside.wait(5)
        with lint_validators._quiet_upstream():
            second_inside.set()
            first_exited.wait(5)

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        assert (sys.stdout, sys.stderr) == original
    finally:
        sys.stdout, sys.stderr = original


# ---------------------------------------------------------------------------
# select_validators mapping
# ---------------------------------------------------------------------------


# Broad rows cover the validators whose source scan globs reach the whole
# common/, events/, and/or history/ tree (see VALIDATOR_AUTO_MAP docstring);
# narrow rows add the domain-specific pass for that directory.
_BROAD_COMMON = {
    "agency_upgrades",
    "building_guards",
    "decisions",
    "dlc_guards",
    "dynamic_tokens",
    "equipment_variants",
    "events",
    "file_paths",
    "gfx_references",
    "ideas",
    "scripted_gui",
    "scripted_params",
    "simplifications",
    "tech_categories",
}
# Same for history/: the common/ broad set minus simplifications, building
# guards, and tech categories, which only reach common/ and events/ upstream.
_BROAD_HISTORY = {
    "agency_upgrades",
    "decisions",
    "dynamic_tokens",
    "equipment_variants",
    "events",
    "file_paths",
    "gfx_references",
    "history",
    "ideas",
    "oob_units",
    "scripted_params",
}


@pytest.mark.parametrize(
    "path,expected",
    [
        (
            "common/national_focus/USA.txt",
            _BROAD_COMMON
            | {
                "characters",
                "focus_tree",
                "modifiers",
                "oob_units",
                "scripted_params",
                "style",
            },
        ),
        (
            "events/Afghanistan.txt",
            _BROAD_COMMON
            | {
                "characters",
                "focus_tree",
                "on_actions",
                "oob_units",
                "scripted_params",
                "style",
            },
        ),
        (
            "common/decisions/USA.txt",
            _BROAD_COMMON
            | {
                "characters",
                "decisions",
                "modifiers",
                "oob_units",
                "scripted_params",
                "style",
            },
        ),
        (
            "common/ideas/USA.txt",
            _BROAD_COMMON | {"history", "modifiers", "oob_units", "style"},
        ),
        (
            "common/on_actions/00_on_actions.txt",
            _BROAD_COMMON
            | {"characters", "events", "on_actions", "oob_units", "simplifications", "style"},
        ),
        ("common/operations/x.txt", _BROAD_COMMON | {"modifiers", "oob_units", "style"}),
        (
            "common/resistance_compliance_modifiers/x.txt",
            _BROAD_COMMON | {"oob_units", "style"},
        ),
        ("common/characters/USA.txt", _BROAD_COMMON | {"characters", "style"}),
        (
            "common/country_leader/USA.txt",
            _BROAD_COMMON | {"characters", "mios", "style"},
        ),
        ("common/modifiers/USA.txt", _BROAD_COMMON | {"style"}),
        ("common/opinion_modifiers/USA.txt", _BROAD_COMMON | {"style"}),
        ("common/dynamic_modifiers/USA.txt", _BROAD_COMMON | {"modifiers", "style"}),
        ("common/modifier_definitions/USA.txt", _BROAD_COMMON | {"modifiers", "style"}),
        ("common/scripted_guis/x.txt", _BROAD_COMMON | {"oob_units", "style"}),
        ("common/ai_strategy/USA.txt", _BROAD_COMMON | {"ai_roles", "style"}),
        (
            "common/military_industrial_organization/organizations/USA.txt",
            _BROAD_COMMON | {"mios", "style"},
        ),
        (
            "common/scientist_traits/USA.txt",
            _BROAD_COMMON | {"scientist_traits", "style"},
        ),
        (
            "common/technologies/USA.txt",
            _BROAD_COMMON | {"history", "technologies", "style"},
        ),
        (
            "common/units/inf.txt",
            _BROAD_COMMON | {"ai_equipment", "ai_navy", "modifiers", "oob_units", "style"},
        ),
        (
            "common/units/equipment/infantry.txt",
            _BROAD_COMMON | {"ai_equipment", "ai_navy", "mios", "modifiers", "oob_units", "style"},
        ),
        ("common/equipment_groups/00_groups.txt", _BROAD_COMMON | {"mios", "style"}),
        ("common/doctrines/x.txt", _BROAD_COMMON | {"mios", "style"}),
        ("history/units/USA_2000.txt", _BROAD_HISTORY | {"oob_units", "style"}),
        (
            "history/countries/USA.txt",
            _BROAD_HISTORY | {"characters", "oob_units", "style"},
        ),
        (
            "interface/usa.gfx",
            {
                "agency_upgrades",
                "decisions",
                "factions",
                "file_paths",
                "gfx_references",
                "ideas",
                "mios",
                "scientist_traits",
                "scripted_gui",
                "scripted_localisation",
            },
        ),
        (
            "interface/x.gui",
            {
                "agency_upgrades",
                "dynamic_tokens",
                "factions",
                "file_paths",
                "gfx_references",
                "ideas",
                "mios",
                "scientist_traits",
                "scripted_gui",
                "scripted_localisation",
            },
        ),
        ("gfx/interface/decisions/category.gfx", {"decisions", "file_paths"}),
        (
            "localisation/english/MD_focus_USA_l_english.yml",
            {
                "decisions",
                "dynamic_tokens",
                "file_paths",
                "focus_tree",
                "gfx_references",
                "ideas",
                "localisation",
                "mios",
                "scripted_gui",
            },
        ),
        ("localisation/french/MD_focus_USA_l_french.yml", set()),
        ("music/01_theme.txt", {"file_paths", "style"}),
        ("descriptor.mod", {"mod_descriptors"}),
    ],
)
def test_select_validators_mapping(path, expected):
    assert set(select_validators([path], set(_ALL_NAMES))) == expected


def test_style_scan_prefixes_include_music():
    assert SCAN_PREFIXES["style"] == ("common/", "events/", "history/", "music/")


def test_select_validators_does_not_route_decisions_for_non_english_localisation():
    selected = select_validators(["localisation/french/MD_focus_USA_l_french.yml"], set(_ALL_NAMES))
    assert "decisions" not in selected


@pytest.mark.parametrize(
    "path",
    [
        "common/ideas/USA.txt",
        "events/USA.txt",
        "history/countries/USA.txt",
        "common/technologies/armor.txt",
        "common/technology_tags/armor.txt",
        "common/bookmarks/00_bookmarks.txt",
        "common/decisions/categories/USA.txt",
        "common/national_focus/USA.txt",
    ],
)
def test_select_validators_routes_equipment_variants_for_consumer_and_context_text(path):
    assert select_validators([path], {"equipment_variants"}) == ["equipment_variants"]


@pytest.mark.parametrize(
    "path",
    [
        "common/technologies/armor.yml",
        "history/countries/USA.gfx",
        "interface/USA.gfx",
        "music/USA.txt",
    ],
)
def test_select_validators_does_not_route_equipment_variants_outside_script_text(path):
    assert "equipment_variants" not in select_validators([path], {"equipment_variants"})


@pytest.mark.parametrize(
    "path",
    [
        "common/characters/USA.txt",
        "common/country_leader/USA.txt",
        "common/modifiers/USA.txt",
        "common/opinion_modifiers/USA.txt",
    ],
)
def test_select_validators_does_not_route_modifiers_outside_scan_domain(path):
    assert "modifiers" not in select_validators([path], set(_ALL_NAMES))


def test_select_validators_dedups_across_files():
    got = select_validators(["common/ideas/USA.txt", "common/ideas/CAN.txt"], set(_ALL_NAMES))
    assert got == sorted(_BROAD_COMMON | {"history", "modifiers", "oob_units", "style"})


def test_select_validators_mode_all_is_fast_set():
    got = select_validators(None, set(_ALL_NAMES))
    assert got == sorted(
        set(_ALL_NAMES) - SLOW_VALIDATORS - {"common_mistakes", "standardization", "mesh_textures"}
    )


def test_select_validators_empty_scope_selects_nothing():
    assert select_validators([], set(_ALL_NAMES)) == []


def test_select_validators_auto_excludes_dedicated_common_mistakes():
    assert not any("common_mistakes" in validators for _, validators in VALIDATOR_AUTO_MAP)
    assert "common_mistakes" not in select_validators(["common/x.txt"], set(_ALL_NAMES))
    assert "common_mistakes" not in select_validators(None, set(_ALL_NAMES))


def test_select_validators_never_auto_selects_globals():
    paths = [
        "common/national_focus/USA.txt",
        "events/X.txt",
        "history/countries/USA.txt",
        "localisation/english/x_l_english.yml",
        "interface/x.gfx",
    ]
    got = set(select_validators(paths, set(_ALL_NAMES)))
    assert not got & {"variables", "set_variables", "cosmetic_tags"}
    assert not got & (SLOW_VALIDATORS | {"standardization", "mesh_textures"})


def test_select_validators_intersects_available():
    got = select_validators(["common/national_focus/USA.txt"], {"focus_tree"})
    assert got == ["focus_tree"]


# ---------------------------------------------------------------------------
# run_validators_for_lint
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_run_validators_for_lint_forwards_current_upstream_args(real_mod_root):
    upstream_args = _upstream_args(real_mod_root)
    if not upstream_args:
        pytest.skip("no validator takes arguments in this checkout")
    name, args = sorted(upstream_args.items())[0]
    runner = FakeRunner(names=[name])
    entries, _issues = run_validators_for_lint(
        runner,
        [name],
        staged_only=False,
        relevant_set=None,
        mod_root=real_mod_root,
    )

    assert entries[0]["ok"] is True
    assert runner.scope_calls == [
        {
            "name": name,
            "files": None,
            "post_filter": True,
            "args": args,
        }
    ]


def test_run_validators_scopes_and_reports_mod_wide():
    runner = FakeRunner(
        results={
            "focus_tree": {
                "ok": True,
                "issues": [
                    _issue("common/national_focus/USA.txt", line=42),
                    _issue("common/national_focus/OTHER.txt"),
                ],
            }
        }
    )
    entries, issues = run_validators_for_lint(
        runner,
        ["focus_tree"],
        staged_only=False,
        relevant_set={"common/national_focus/USA.txt"},
    )
    assert entries == [
        {"name": "validator:focus_tree", "ok": True, "total": 1, "total_mod_wide": 2}
    ]
    assert runner.scope_calls == [
        {
            "name": "focus_tree",
            "files": ["common/national_focus/USA.txt"],
            "post_filter": False,
        }
    ]
    assert len(issues) == 1
    assert issues[0]["check"] == "validator:focus_tree"
    assert issues[0]["file"] == "common/national_focus/USA.txt"
    assert issues[0]["line"] == 42
    assert issues[0]["category"] == "CAT"


def test_run_equipment_variants_keeps_changed_consumer_warning_location(tmp_path):
    consumer = "history/countries/USA.txt"
    path = tmp_path / consumer
    path.parent.mkdir(parents=True)
    path.write_text("create_equipment_variant = {}\n", encoding="utf-8")
    warning = _issue(
        consumer,
        message="variant equipment technology is unavailable",
        severity="warning",
        line=17,
        category="equipment-variant-unavailable",
    )
    runner = FakeRunner(results={"equipment_variants": {"ok": True, "issues": [warning]}})

    entries, issues = run_validators_for_lint(
        runner,
        ["equipment_variants"],
        staged_only=False,
        relevant_set={consumer},
        mod_root=tmp_path,
    )

    assert entries == [
        {"name": "validator:equipment_variants", "ok": True, "total": 1, "total_mod_wide": 1}
    ]
    assert issues == [
        {
            "check": "validator:equipment_variants",
            "file": consumer,
            "message": "variant equipment technology is unavailable",
            "severity": "warning",
            "line": 17,
            "category": "equipment-variant-unavailable",
        }
    ]


def test_run_equipment_variants_reports_related_warning_for_context_only_edit(tmp_path):
    context = "common/technologies/armor.txt"
    consumer = "history/countries/USA.txt"
    for rel in (context, consumer):
        path = tmp_path / rel
        path.parent.mkdir(parents=True)
        path.write_text("x = 1\n", encoding="utf-8")
    warning = _issue(
        consumer,
        message="variant equipment technology is unavailable",
        severity="warning",
        line=17,
        category="equipment-variant-unavailable",
    )
    runner = FakeRunner(results={"equipment_variants": {"ok": True, "issues": [warning]}})

    entries, issues = run_validators_for_lint(
        runner,
        ["equipment_variants"],
        staged_only=False,
        relevant_set={context},
        mod_root=tmp_path,
    )

    assert entries == [
        {
            "name": "validator:equipment_variants",
            "ok": True,
            "total": 0,
            "related": 1,
            "total_mod_wide": 1,
        }
    ]
    assert issues == [
        {
            "check": "validator:equipment_variants",
            "file": consumer,
            "message": "variant equipment technology is unavailable",
            "severity": "warning",
            "line": 17,
            "category": "equipment-variant-unavailable",
            "scope": "related",
        }
    ]


def test_run_equipment_variants_related_plus_suppressed_retained_in_census(tmp_path):
    """Regression: a context-only edit surfaces related findings while the
    runner also drops manifest-backed ones. `total` stays on-scope (zero),
    `related` counts the cross-file warning, and `total_mod_wide` reflects
    the full mod-wide census (related + suppressed). The lint bridge must
    not re-run suppression; the runner-supplied count is what gets added.
    """
    context = "common/technologies/armor.txt"
    consumer = "history/countries/USA.txt"
    for rel in (context, consumer):
        path = tmp_path / rel
        path.parent.mkdir(parents=True)
        path.write_text("x = 1\n", encoding="utf-8")
    warning = _issue(
        consumer,
        message="variant equipment technology is unavailable",
        severity="warning",
        line=17,
        category="equipment-variant-unavailable",
    )
    runner = FakeRunner(
        results={
            "equipment_variants": {
                "ok": True,
                "issues": [warning],
                "suppressed": 3,
                "suppression_source": ".claude/docs/known-false-positives.md",
            }
        }
    )

    entries, issues = run_validators_for_lint(
        runner,
        ["equipment_variants"],
        staged_only=False,
        relevant_set={context},
        mod_root=tmp_path,
    )

    assert entries == [
        {
            "name": "validator:equipment_variants",
            "ok": True,
            "total": 0,
            "related": 1,
            "suppressed_mod_wide": 3,
            "suppression_source": ".claude/docs/known-false-positives.md",
            "total_mod_wide": 4,
        }
    ]
    assert len(issues) == 1
    assert issues[0]["scope"] == "related"


@pytest.mark.parametrize("mode", ["changed", "staged"])
def test_event_pool_without_spaces_reports_related_warning(tmp_path, mode):
    init_repo(tmp_path)
    hooks = tmp_path / "test-hooks"
    hooks.mkdir()
    git(tmp_path, "config", "core.hooksPath", str(hooks))
    seed_all_scripts(tmp_path, {})
    consumer = "history/countries/USA.txt"
    consumer_path = tmp_path / consumer
    consumer_path.parent.mkdir(parents=True)
    consumer_path.write_text("create_equipment_variant = {}\n", encoding="utf-8")
    git(tmp_path, "add", "history", "tools")
    git(tmp_path, "commit", "-qm", "seed unchanged consumer")

    context = "common/on_actions/event_pool.txt"
    context_path = tmp_path / context
    context_path.parent.mkdir(parents=True)
    context_path.write_text("events={ TEST.1 }\n", encoding="utf-8")
    if mode == "staged":
        git(tmp_path, "add", context)
    runner = FakeRunner(
        names=["equipment_variants"],
        results={"equipment_variants": {"ok": True, "issues": [_issue(consumer)]}},
    )

    out = lint_tool(tmp_path, mode=mode, validators=["auto"], validator_runner=runner)

    assert out["validators_run"] == ["equipment_variants"]
    assert runner.calls == [{"name": "equipment_variants", "staged_only": False}]
    assert out["issues"] == [
        {
            "check": "validator:equipment_variants",
            "file": consumer,
            "message": "bad",
            "severity": "warning",
            "category": "CAT",
            "scope": "related",
        }
    ]


@pytest.mark.parametrize("event_call", ["country_event = TEST.1", "events={ TEST.1 }"])
def test_removed_event_call_keeps_related_warning_in_staged_mode(tmp_path, event_call):
    init_repo(tmp_path)
    hooks = tmp_path / "test-hooks"
    hooks.mkdir()
    git(tmp_path, "config", "core.hooksPath", str(hooks))
    context = "common/scripted_effects/event_dispatch.txt"
    consumer = "history/countries/USA.txt"
    for rel, content in (
        (context, f"{event_call}\n"),
        (consumer, "create_equipment_variant = {}\n"),
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    git(tmp_path, "add", "common", "history")
    git(tmp_path, "commit", "-qm", "seed event context")
    (tmp_path / context).write_text("x = 1\n", encoding="utf-8")
    git(tmp_path, "add", context)

    runner = FakeRunner(
        results={
            "equipment_variants": {
                "ok": True,
                "issues": [
                    _issue(
                        consumer,
                        message="variant equipment technology is unavailable",
                        line=2,
                        category="equipment-variant-unavailable",
                    )
                ],
            }
        }
    )
    entries, issues = run_validators_for_lint(
        runner,
        ["equipment_variants"],
        staged_only=True,
        relevant_set={context},
        mod_root=tmp_path,
    )

    assert runner.calls == [{"name": "equipment_variants", "staged_only": False}]
    assert entries[0]["related"] == 1
    assert issues[0]["file"] == consumer
    assert issues[0]["scope"] == "related"


@pytest.mark.parametrize("mode", ["changed", "staged"])
def test_deleted_country_context_reports_related_warning(tmp_path, mode):
    init_repo(tmp_path)
    hooks = tmp_path / "test-hooks"
    hooks.mkdir()
    git(tmp_path, "config", "core.hooksPath", str(hooks))
    seed_all_scripts(tmp_path, {})
    context = "history/countries/USA.txt"
    consumer = "events/USA.txt"
    for rel, content in (
        (context, "set_technology = { armor_tech = 1 }\n"),
        (consumer, "create_equipment_variant = {}\n"),
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    git(tmp_path, "add", "history", "events", "tools")
    git(tmp_path, "commit", "-qm", "seed country context and consumer")
    (tmp_path / context).unlink()
    if mode == "staged":
        git(tmp_path, "add", "-u", context)
    runner = FakeRunner(
        names=["equipment_variants"],
        results={"equipment_variants": {"ok": True, "issues": [_issue(consumer)]}},
    )

    out = lint_tool(tmp_path, mode=mode, validators=["auto"], validator_runner=runner)

    assert out["validators_run"] == ["equipment_variants"]
    assert runner.calls == [{"name": "equipment_variants", "staged_only": False}]
    assert out["issues"][0]["file"] == consumer
    assert out["issues"][0]["scope"] == "related"
    assert all(check["skipped"] == "no files in scope" for check in out["checks"][:3])


# Opens every file in its scope, as the mod's checks do.
_OPENS_ITS_FILES = (
    ISSUE_CLASS
    + """
from pathlib import Path

class Validator:
    TITLE = "Opens its files"

    def __init__(self, mod_path, staged_only=False, **_kwargs):
        self.mod_path, self.staged_only, self.staged_files = mod_path, staged_only, None
        self._issues = []

    def _collect_files(self, ignore_staged=False):
        return self.staged_files if self.staged_only and not ignore_staged else []

    def run_all_validations(self):
        for file in self._collect_files():
            if "bad" in (Path(self.mod_path) / file).read_text(encoding="utf-8"):
                self._issues.append(_Issue(severity="error", message="bad", file=file, line=1))
"""
)


@pytest.mark.parametrize("validators", [None, ["auto"]])
@pytest.mark.parametrize(
    "change", ["deleted", "renamed", "added then deleted", "edited then deleted"]
)
def test_lint_checks_the_files_next_to_a_deleted_one(tmp_path, validators, change):
    init_repo(tmp_path)
    hooks = tmp_path / "test-hooks"
    hooks.mkdir()
    git(tmp_path, "config", "core.hooksPath", str(hooks))
    seed_all_scripts(tmp_path, {})
    (tmp_path / "tools" / "validation").mkdir()
    plant_validator(tmp_path, "style", _OPENS_ITS_FILES)
    events = tmp_path / "events"
    events.mkdir()
    gone, kept = events / "gone.txt", events / "kept.txt"
    kept.write_text("good\n", encoding="utf-8")
    if change != "added then deleted":
        gone.write_text("good\n", encoding="utf-8")
    git(tmp_path, "add", "events", "tools")
    git(tmp_path, "commit", "-qm", "seed")

    if change == "deleted":
        git(tmp_path, "rm", "-q", "events/gone.txt")
    elif change == "renamed":
        git(tmp_path, "mv", "events/gone.txt", "events/moved.txt")
    else:
        gone.write_text("new\n", encoding="utf-8")
        git(tmp_path, "add", "events/gone.txt")
        gone.unlink()
    kept.write_text("bad\n", encoding="utf-8")

    out = lint_tool(tmp_path, mode="changed", validators=validators)

    assert out["ok"] is True, out["checks"]
    assert [(i["check"], i["file"], i["message"]) for i in out["issues"]] == [
        ("validator:style", "events/kept.txt", "bad")
    ]


def test_a_scope_of_deleted_files_alone_checks_nothing(tmp_path):
    runner = FakeRunner(names=["ideas"])

    entries, issues = run_validators_for_lint(
        runner,
        ["ideas"],
        staged_only=False,
        relevant_set={"common/ideas/gone.txt"},
        mod_root=tmp_path,
    )

    assert runner.scope_calls == [{"name": "ideas", "files": [], "post_filter": False}]
    assert entries[0]["ok"] is True
    assert issues == []


@pytest.mark.parametrize("mode", ["changed", "staged"])
def test_renamed_context_to_unrouted_path_reports_related_warning(tmp_path, mode):
    init_repo(tmp_path)
    hooks = tmp_path / "test-hooks"
    hooks.mkdir()
    git(tmp_path, "config", "core.hooksPath", str(hooks))
    seed_all_scripts(tmp_path, {})
    context = "common/technologies/armor.txt"
    consumer = "history/countries/USA.txt"
    for rel, content in (
        (context, "armor_tech = { allow = { always = yes } }\n"),
        (consumer, "create_equipment_variant = {}\n"),
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    git(tmp_path, "add", "common", "history", "tools")
    git(tmp_path, "commit", "-qm", "seed technology context and consumer")
    (tmp_path / "archive").mkdir()
    git(tmp_path, "mv", context, "archive/armor.txt")
    runner = FakeRunner(
        names=["equipment_variants"],
        results={"equipment_variants": {"ok": True, "issues": [_issue(consumer)]}},
    )

    out = lint_tool(tmp_path, mode=mode, validators=["auto"], validator_runner=runner)

    assert out["validators_run"] == ["equipment_variants"]
    assert runner.calls == [{"name": "equipment_variants", "staged_only": False}]
    assert out["issues"][0]["file"] == consumer
    assert out["issues"][0]["scope"] == "related"


def test_related_warnings_follow_scoped_validator_findings(tmp_path):
    context = "common/technologies/armor.txt"
    consumer = "history/countries/USA.txt"
    for rel in (context, consumer):
        path = tmp_path / rel
        path.parent.mkdir(parents=True)
        path.write_text("x = 1\n", encoding="utf-8")
    runner = FakeRunner(
        results={
            "equipment_variants": {"ok": True, "issues": [_issue(consumer)]},
            "history": {"ok": True, "issues": [_issue(context)]},
        }
    )

    _, issues = run_validators_for_lint(
        runner,
        ["equipment_variants", "history"],
        staged_only=False,
        relevant_set={context},
        mod_root=tmp_path,
    )

    assert [issue["check"] for issue in issues] == [
        "validator:history",
        "validator:equipment_variants",
    ]
    assert issues[1]["scope"] == "related"


def test_run_validators_attributes_fileless_issues_from_the_message(mod_with_files):
    # `validate_events` emits `f"{eid} - {filename}"`, which upstream's location
    # regexes don't match, so `file` lands empty. The filename is still in the
    # message: recover it, then scope on the real path.
    runner = FakeRunner(
        mod_root=mod_with_files,
        results={
            "events": {
                "ok": True,
                "issues": [
                    _issue("", message="ALG.2001 - Algeria.txt"),
                    _issue("", message="BRA.1 - Brazil.txt"),
                ],
            }
        },
    )
    entries, issues = run_validators_for_lint(
        runner,
        ["events"],
        staged_only=False,
        relevant_set={"events/Algeria.txt"},
        mod_root=mod_with_files,
    )
    assert entries == [{"name": "validator:events", "ok": True, "total": 1, "total_mod_wide": 2}]
    assert [i["file"] for i in issues] == ["events/Algeria.txt"]


def test_run_validators_resolves_basename_only_issues(mod_with_files):
    # validate_localisation.py:92,102 emits os.path.basename(filename). Exact
    # matching dropped these outright: the drop half of the scoping bug.
    runner = FakeRunner(
        mod_root=mod_with_files,
        results={
            "localisation": {
                "ok": True,
                "issues": [_issue("MD_focus_AST_l_english.yml", line=2, category="mangled")],
            }
        },
    )
    entries, issues = run_validators_for_lint(
        runner,
        ["localisation"],
        staged_only=False,
        relevant_set={"localisation/english/MD_focus_AST_l_english.yml"},
        mod_root=mod_with_files,
    )
    assert entries[0]["total"] == 1
    assert issues[0]["file"] == "localisation/english/MD_focus_AST_l_english.yml"
    assert issues[0]["line"] == 2


def test_run_validators_keeps_an_issue_with_a_second_place_in_scope(mod_with_files):
    duplicate = _issue(
        "events/Algeria.txt", "ID defined twice, also at events/Brazil.txt:7", line=3
    )
    runner = FakeRunner(
        mod_root=mod_with_files, results={"events": {"ok": True, "issues": [duplicate]}}
    )
    entries, issues = run_validators_for_lint(
        runner,
        ["events"],
        staged_only=False,
        relevant_set={"events/Brazil.txt"},
        mod_root=mod_with_files,
    )
    assert entries[0]["total"] == 1
    assert [(i["file"], i["line"]) for i in issues] == [("events/Algeria.txt", 3)]


def test_run_validators_caps_unattributable_issues(mod_with_files):
    # The flood half: 762 fileless `events` issues used to merge wholesale at
    # 137 KB regardless of scope. Report the count, sample the detail.
    many = [_issue("", message=f"{n} orphaned keys") for n in range(50)]
    runner = FakeRunner(mod_root=mod_with_files, results={"events": {"ok": True, "issues": many}})
    entries, issues = run_validators_for_lint(
        runner,
        ["events"],
        staged_only=False,
        relevant_set={"events/Algeria.txt"},
        mod_root=mod_with_files,
    )
    assert entries[0]["total"] == 0
    assert entries[0]["unattributed"] == 50
    assert len(issues) == UNATTRIBUTED_SAMPLE
    assert all(i["scope"] == "unattributed" for i in issues)


def test_run_validators_drops_off_scope_issues_resolved_from_message(mod_with_files):
    runner = FakeRunner(
        mod_root=mod_with_files,
        results={"events": {"ok": True, "issues": [_issue("", message="BRA.1 - Brazil.txt")]}},
    )
    entries, issues = run_validators_for_lint(
        runner,
        ["events"],
        staged_only=False,
        relevant_set={"events/Algeria.txt"},
        mod_root=mod_with_files,
    )
    assert entries[0]["total"] == 0
    assert "unattributed" not in entries[0]
    assert issues == []


def test_run_validators_total_matches_issues_returned(mod_with_files):
    runner = FakeRunner(
        mod_root=mod_with_files,
        results={
            "events": {
                "ok": True,
                "issues": [
                    _issue("", message="ALG.1 - Algeria.txt"),
                    _issue("", message="ALG.2 - Algeria.txt"),
                    _issue("", message="BRA.1 - Brazil.txt"),
                ],
            }
        },
    )
    entries, issues = run_validators_for_lint(
        runner,
        ["events"],
        staged_only=False,
        relevant_set={"events/Algeria.txt"},
        mod_root=mod_with_files,
    )
    assert entries[0]["total"] == len(issues) == 2


def test_run_validators_fileless_not_marked_without_scope(mod_with_files):
    runner = FakeRunner(results={"events": {"ok": True, "issues": [_issue("", message="x")]}})
    entries, issues = run_validators_for_lint(
        runner, ["events"], staged_only=False, relevant_set=None, mod_root=mod_with_files
    )
    assert "unattributed" not in entries[0]
    assert "scope" not in issues[0]


def test_run_validators_omits_falsy_line():
    runner = FakeRunner(results={"history": {"ok": True, "issues": [_issue("history/a.txt")]}})
    _, issues = run_validators_for_lint(runner, ["history"], staged_only=False, relevant_set=None)
    assert "line" not in issues[0]


def test_run_validators_failure_isolated():
    runner = FakeRunner(
        results={
            "focus_tree": {"ok": False, "error": "import blew up"},
            "history": {"ok": True, "issues": [_issue("history/a.txt")]},
        }
    )
    entries, issues = run_validators_for_lint(
        runner, ["focus_tree", "history"], staged_only=False, relevant_set=None
    )
    assert entries[0] == {"name": "validator:focus_tree", "ok": False, "error": "import blew up"}
    assert entries[1]["ok"] is True
    assert len(issues) == 1


def test_run_validators_no_scope_no_mod_wide_key():
    runner = FakeRunner(results={"history": {"ok": True, "issues": [_issue("history/a.txt")]}})
    entries, _ = run_validators_for_lint(runner, ["history"], staged_only=False, relevant_set=None)
    assert "total_mod_wide" not in entries[0]


# ---------------------------------------------------------------------------
# lint_tool integration (stub scripts + FakeRunner)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "mode,staged_only",
    [("changed", False), ("staged", True), ("all", False)],
)
@pytest.mark.parametrize("scope", ["common", "events", "history", "music"])
def test_lint_default_runs_style_validator_for_script_scope(tmp_path, mode, staged_only, scope):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    (tmp_path / "descriptor.mod").write_text('name = "x"\n')
    script_file = tmp_path / scope / "x.txt"
    script_file.parent.mkdir()
    script_file.write_text("x = 1\n")
    if mode == "staged":
        git(tmp_path, "add", f"{scope}/x.txt")

    runner = FakeRunner(names=["style"])
    out = lint_tool(tmp_path, mode=mode, validator_runner=runner)

    assert out["ok"] is True
    assert out["validators_run"] == ["style"]
    assert out["failed_checks"] == []
    assert runner.calls == [{"name": "style", "staged_only": staged_only}]
    assert any(c["name"] == "validator:style" for c in out["checks"])


def test_lint_staged_mode_runs_default_validator_for_non_ascii_path(tmp_path):
    init_repo(tmp_path)
    git(tmp_path, "config", "core.quotePath", "true")
    (tmp_path / "events").mkdir()
    (tmp_path / "events" / "café.txt").write_text("x\n", encoding="utf-8")
    git(tmp_path, "add", "--", "events/café.txt")
    runner = FakeRunner(names=["style"])

    out = lint_tool(tmp_path, mode="staged", checks=["mod_encoding"], validator_runner=runner)

    assert out["validators_run"] == ["style"]
    assert [Path(f).as_posix() for f in runner.scope_calls[0]["files"]] == ["events/café.txt"]


def test_lint_default_clean_tree_runs_no_validators(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    git(tmp_path, "add", "tools")
    git(tmp_path, "commit", "-qm", "add lint fixtures")
    runner = FakeRunner(names=["style"])

    out = lint_tool(tmp_path, validator_runner=runner)

    assert out["ok"] is True
    assert out["validators_run"] == []
    assert runner.calls == []
    assert not [c for c in out["checks"] if c["name"].startswith("validator:")]


def test_lint_default_non_script_scope_runs_no_validators(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    (tmp_path / "descriptor.mod").write_text('name = "x"\n')
    runner = FakeRunner(names=["style"])

    out = lint_tool(tmp_path, files=["descriptor.mod"], validator_runner=runner)

    assert out["ok"] is True
    assert out["validators_run"] == []
    assert runner.calls == []
    assert not [c for c in out["checks"] if c["name"].startswith("validator:")]


def test_lint_explicit_empty_validators_disables_validator_runs(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    runner = FakeRunner(names=["style"])
    out = lint_tool(tmp_path, validators=[], validator_runner=runner)
    assert out["ok"] is True
    assert out["validators_run"] == []
    assert runner.calls == []
    assert not [c for c in out["checks"] if c["name"].startswith("validator:")]


def test_lint_unavailable_default_style_is_a_failed_check(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    script_file = tmp_path / "events" / "x.txt"
    script_file.parent.mkdir()
    script_file.write_text("x = 1\n")
    runner = FakeRunner(names=[])
    out = lint_tool(tmp_path, validator_runner=runner)
    assert out["ok"] is False
    # Nothing ran: the setup failure blocks the run, and validators_run says so.
    assert out["validators_run"] == []
    assert out["failed_checks"] == ["validator:style"]
    assert runner.calls == []
    style = next(c for c in out["checks"] if c["name"] == "validator:style")
    assert style["ok"] is False
    assert "unavailable" in style["error"]
    assert all(c["ok"] for c in out["checks"] if not c["name"].startswith("validator:"))


def test_lint_requested_validator_failure_sets_top_level_failure(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    runner = FakeRunner(names=["history"], results={"history": {"ok": False, "error": "boom"}})
    out = lint_tool(tmp_path, validators=["history"], validator_runner=runner)
    assert out["ok"] is False
    assert out["failed_checks"] == ["validator:history"]
    assert all(c["ok"] for c in out["checks"] if not c["name"].startswith("validator:"))


def test_lint_validators_auto_runs_style_for_music_scope(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    changed = tmp_path / "music" / "song.txt"
    changed.parent.mkdir(parents=True)
    changed.write_text("track = {}\n")

    runner = FakeRunner(names=["file_paths", "style"])
    out = lint_tool(tmp_path, mode="changed", validators=["auto"], validator_runner=runner)

    assert out["validators_run"] == ["file_paths", "style"]
    assert runner.calls == [
        {"name": "file_paths", "staged_only": False},
        {"name": "style", "staged_only": False},
    ]


def test_lint_validators_auto_merges_and_scopes(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    changed = tmp_path / "common" / "national_focus" / "USA.txt"
    changed.parent.mkdir(parents=True)
    changed.write_text("focus_tree = {}\n")

    runner = FakeRunner(
        names=["focus_tree", "modifiers", "scripted_params", "simplifications", "style"],
        results={
            "focus_tree": {
                "ok": True,
                "issues": [
                    _issue("common/national_focus/USA.txt", line=7),
                    _issue("common/national_focus/UNTOUCHED.txt"),
                ],
            }
        },
    )
    out = lint_tool(tmp_path, mode="changed", validators=["auto"], validator_runner=runner)
    assert out["validators_run"] == [
        "focus_tree",
        "modifiers",
        "scripted_params",
        "simplifications",
        "style",
    ]
    ft = next(c for c in out["checks"] if c["name"] == "validator:focus_tree")
    assert ft["total"] == 1
    assert ft["total_mod_wide"] == 2
    v_issues = [i for i in out["issues"] if i["check"] == "validator:focus_tree"]
    assert len(v_issues) == 1
    assert v_issues[0]["file"] == "common/national_focus/USA.txt"
    assert out["counts"]["warning"] >= 1


_SYNTHETIC_EQUIPMENT_VARIANTS = """
from pathlib import Path

class Issue:
    def __init__(self, **fields):
        self.fields = fields

    def to_dict(self):
        return dict(self.fields)

class Validator:
    def __init__(self, mod_path, use_colors=True, staged_only=False):
        self.root = Path(mod_path)
        self._issues = []

    def run_all_validations(self):
        consumer = self.root / "history/countries/USA.txt"
        context = self.root / "common/technologies/armor.txt"
        if "create_equipment_variant" not in consumer.read_text(encoding="utf-8"):
            return
        if "armor_equipment_technology_available = yes" in context.read_text(encoding="utf-8"):
            return
        self._issues = [Issue(
            file="history/countries/USA.txt",
            line=3,
            severity="warning",
            category="equipment-variant-unavailable",
            message="armor equipment technology is unavailable",
        )]
"""


def test_lint_equipment_variant_context_edit_reruns_validator_and_unlock_clears_warning(tmp_path):
    # Synthetic upstream module exercises ValidatorRunner's isolated process
    # and lint's changed-file scope without requiring a full mod checkout.
    init_repo(tmp_path)
    # Some developer machines install a global pre-commit template; this test
    # needs a reliable local commit to leave only the context file changed.
    hooks = tmp_path / "test-hooks"
    hooks.mkdir()
    git(tmp_path, "config", "core.hooksPath", str(hooks))
    seed_all_scripts(tmp_path, {})
    validator = tmp_path / "tools" / "validation" / "validate_equipment_variants.py"
    validator.parent.mkdir(parents=True)
    validator.write_text(_SYNTHETIC_EQUIPMENT_VARIANTS, encoding="utf-8")
    consumer = tmp_path / "history" / "countries" / "USA.txt"
    consumer.parent.mkdir(parents=True)
    consumer.write_text("create_equipment_variant = {\n  type = test_hull\n}\n", encoding="utf-8")
    git(tmp_path, "add", "history", "tools")
    git(tmp_path, "commit", "-qm", "seed unchanged variant consumer")

    context = tmp_path / "common" / "technologies" / "armor.txt"
    context.parent.mkdir(parents=True)
    context.write_text("armor_equipment_technology_available = no\n", encoding="utf-8")
    runner = ValidatorRunner(tmp_path)
    settings = Settings(mod_root=tmp_path, vanilla_path=None, cache_dir=tmp_path / "cache")

    direct = validate_tool(settings, runner, validator="equipment_variants")
    assert direct["ok"] is True
    assert direct["counts"]["warning"] == 1
    assert direct["issues"][0]["file"] == "history/countries/USA.txt"

    lint = lint_tool(tmp_path, mode="changed", validators=["auto"], validator_runner=runner)
    assert lint["ok"] is True
    assert lint["validators_run"] == ["equipment_variants"]
    entry = next(c for c in lint["checks"] if c["name"] == "validator:equipment_variants")
    assert entry["total"] == 0
    assert entry["related"] == 1
    assert lint["counts"]["warning"] == 1
    assert lint["issues"] == [
        {
            "check": "validator:equipment_variants",
            "file": "history/countries/USA.txt",
            "message": "armor equipment technology is unavailable",
            "severity": "warning",
            "line": 3,
            "category": "equipment-variant-unavailable",
            "scope": "related",
        }
    ]

    context.write_text("armor_equipment_technology_available = yes\n", encoding="utf-8")
    unlocked = lint_tool(tmp_path, mode="changed", validators=["auto"], validator_runner=runner)
    assert unlocked["validators_run"] == ["equipment_variants"]
    assert unlocked["counts"]["warning"] == 0
    assert unlocked["issues"] == []
    assert validate_tool(settings, runner, validator="equipment_variants")["issues"] == []


def test_lint_equipment_variant_related_warnings_respect_response_budget(tmp_path):
    seed_all_scripts(tmp_path, {})
    context = "common/technologies/armor.txt"
    consumer = "history/countries/USA.txt"
    for rel in (context, consumer):
        path = tmp_path / rel
        path.parent.mkdir(parents=True)
        path.write_text("x = 1\n", encoding="utf-8")
    warnings = [_issue(consumer, message=f"{i}: {'x' * 200}", line=i + 1) for i in range(1_000)]
    runner = FakeRunner(results={"equipment_variants": {"ok": True, "issues": warnings}})

    out = lint_tool(
        tmp_path,
        files=[context],
        validators=["auto"],
        limit=1_000,
        validator_runner=runner,
    )

    entry = next(c for c in out["checks"] if c["name"] == "validator:equipment_variants")
    assert entry["total"] == 0
    assert entry["related"] == 1_000
    assert entry["total_mod_wide"] == 1_000
    assert out["counts"]["warning"] == 1_000
    assert out["issues_total_after_filter"] == 1_000
    assert out["truncated"] is True
    assert 0 < len(out["issues"]) < 1_000
    assert len(json.dumps(out).encode("utf-8")) <= BUDGET_BYTES


def test_lint_validators_auto_does_not_duplicate_common_mistakes(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    changed = tmp_path / "common" / "x.txt"
    changed.parent.mkdir(parents=True)
    changed.write_text("x = 1\n")

    runner = FakeRunner(names=["common_mistakes", "style"])
    out = lint_tool(
        tmp_path,
        mode="changed",
        checks=["common_mistakes"],
        validators=["auto"],
        validator_runner=runner,
    )

    assert out["validators_run"] == ["style"]
    assert runner.calls == [{"name": "style", "staged_only": False}]
    assert [c["name"] for c in out["checks"]].count("common_mistakes") == 1
    assert not any(c["name"] == "validator:common_mistakes" for c in out["checks"])


def test_lint_validators_explicit_union_with_auto(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    changed = tmp_path / "history" / "countries" / "USA.txt"
    changed.parent.mkdir(parents=True)
    changed.write_text("x = 1\n")

    runner = FakeRunner(names=["history", "style", "variables"])
    out = lint_tool(
        tmp_path, mode="changed", validators=["auto", "variables"], validator_runner=runner
    )
    assert out["validators_run"] == ["history", "style", "variables"]


def test_lint_validators_unknown_isolated(tmp_path):
    init_repo(tmp_path)
    runner = FakeRunner(names=["focus_tree"])
    out = lint_tool(tmp_path, validators=["nonsense"], validator_runner=runner)
    assert out["ok"] is False
    assert out["failed_checks"] == ["validator:nonsense"]
    assert out["validators_run"] == []
    assert runner.calls == []
    entry = next(c for c in out["checks"] if c["name"] == "validator:nonsense")
    assert entry["ok"] is False
    assert "nonsense" in entry["error"]
    assert "focus_tree" in entry["error"]


def test_lint_validators_unknown_among_valid_still_runs_valid(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    (tmp_path / "descriptor.mod").write_text('name = "x"\n')
    runner = FakeRunner(
        names=["focus_tree"],
        results={"focus_tree": {"ok": True, "issues": [_issue("common/x.txt")]}},
    )
    out = lint_tool(
        tmp_path, mode="all", validators=["focus_tree", "nonsense"], validator_runner=runner
    )
    assert out["ok"] is False
    assert out["failed_checks"] == ["validator:nonsense"]
    assert out["validators_run"] == ["focus_tree"]
    assert runner.calls == [{"name": "focus_tree", "staged_only": False}]
    unknown_entry = next(c for c in out["checks"] if c["name"] == "validator:nonsense")
    assert unknown_entry["ok"] is False
    assert "nonsense" in unknown_entry["error"]
    focus_entry = next(c for c in out["checks"] if c["name"] == "validator:focus_tree")
    assert focus_entry["ok"] is True
    assert focus_entry["total"] == 1
    assert any(i["check"] == "validator:focus_tree" for i in out["issues"])


def test_lint_validators_unknown_with_auto_still_runs_auto_selected(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    changed = tmp_path / "history" / "countries" / "USA.txt"
    changed.parent.mkdir(parents=True)
    changed.write_text("x = 1\n")

    runner = FakeRunner(names=["history", "style"])
    out = lint_tool(
        tmp_path, mode="changed", validators=["auto", "nonsense"], validator_runner=runner
    )
    assert out["ok"] is False
    assert out["failed_checks"] == ["validator:nonsense"]
    assert out["validators_run"] == ["history", "style"]
    assert runner.calls == [
        {"name": "history", "staged_only": False},
        {"name": "style", "staged_only": False},
    ]
    entry = next(c for c in out["checks"] if c["name"] == "validator:nonsense")
    assert entry["ok"] is False
    assert "nonsense" in entry["error"]


def test_lint_validators_star_excludes_slow(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    runner = FakeRunner(names=["focus_tree", "unused_scripted", "unused_textures"])
    out = lint_tool(tmp_path, validators=["*"], validator_runner=runner)
    assert out["validators_run"] == ["focus_tree"]


def test_lint_validators_clean_tree_auto_selects_nothing(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    runner = FakeRunner()
    out = lint_tool(tmp_path, mode="changed", validators=["auto"], validator_runner=runner)
    # _seed_all_scripts creates untracked stub scripts under tools/, which map
    # to no validator domain.
    assert out["validators_run"] == []
    assert runner.calls == []


def test_lint_validators_counts_only(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    runner = FakeRunner(
        names=["history"],
        results={"history": {"ok": True, "issues": [_issue("history/a.txt")]}},
    )
    out = lint_tool(tmp_path, validators=["history"], counts_only=True, validator_runner=runner)
    assert "issues" not in out
    assert any(c["name"] == "validator:history" for c in out["checks"])


def test_lint_tick_spot_check_is_explicit_only_and_aggregates_counts(tmp_path, monkeypatch):
    init_repo(tmp_path)
    (tmp_path / "events").mkdir()
    (tmp_path / "events/a.txt").touch()
    findings = [
        {"severity": "high", "file": "events/a.txt", "line": 3, "message": "danger"},
        {"severity": "low", "file": "events/a.txt", "line": 8, "message": "note"},
    ]
    monkeypatch.setattr(
        linting_tools,
        "tick_spot_check_tool",
        lambda root, files, **kwargs: {
            "ok": True,
            "findings": findings[:1],
            "diagnostics": [{"fatal": True, "file": "events/a.txt", "line": 9, "message": "fatal"}],
            "severity_counts": {"error": 2, "warning": 0, "info": 1},
            "diagnostics_summary": {"fatal": 1, "warning": 0, "suppressed": 0},
        },
    )
    out = lint_tool(
        tmp_path,
        files=["events/a.txt"],
        checks=["tick_spot_check"],
        validators=[],
        limit=1,
    )
    assert out["checks_run"] == ["tick_spot_check"]
    assert out["counts"] == {"error": 2, "warning": 0, "info": 1}
    assert out["issues_total_after_filter"] == 3
    assert out["truncated"] is True
    assert len(out["issues"]) == 1
    check = out["checks"][0]
    assert check["diagnostics_summary"]["fatal"] == 1

    counts = lint_tool(
        tmp_path,
        files=["events/a.txt"],
        checks=["tick_spot_check"],
        validators=[],
        counts_only=True,
    )
    assert "issues" not in counts
    assert counts["counts"] == {"error": 2, "warning": 0, "info": 1}

    default = lint_tool(tmp_path, files=["events/a.txt"], validators=[])
    assert "tick_spot_check" not in default["checks_run"]


def test_lint_tick_spot_check_empty_explicit_scope_skips(tmp_path, monkeypatch):
    init_repo(tmp_path)

    def should_not_run(*args, **kwargs):
        raise AssertionError("empty scope must not invoke scanner")

    monkeypatch.setattr(linting_tools, "tick_spot_check_tool", should_not_run)
    out = lint_tool(
        tmp_path,
        files=[],
        checks=["tick_spot_check"],
        validators=[],
    )
    assert out["ok"] is True
    assert out["checks"][0]["skipped"] == "no files in scope"


def test_lint_validators_truncation(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    many = [_issue(f"history/{n}.txt") for n in range(20)]
    runner = FakeRunner(names=["history"], results={"history": {"ok": True, "issues": many}})
    out = lint_tool(tmp_path, mode="all", validators=["history"], limit=5, validator_runner=runner)
    assert out["truncated"] is True
    assert out["issues_total_after_filter"] == 20
    assert len(out["issues"]) == 5


def test_lint_staged_mode_passes_staged_only(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    staged = tmp_path / "history" / "countries" / "USA.txt"
    staged.parent.mkdir(parents=True)
    staged.write_text("x = 1\n")
    import subprocess

    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True, capture_output=True)

    runner = FakeRunner(names=["history", "style"])
    out = lint_tool(tmp_path, mode="staged", validators=["auto"], validator_runner=runner)
    assert out["ok"] is True
    assert runner.calls
    assert all(c["staged_only"] is True for c in runner.calls)


def test_lint_validators_severity_floor_applies(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    runner = FakeRunner(
        names=["history"],
        results={
            "history": {
                "ok": True,
                "issues": [
                    _issue("history/a.txt", severity="warning"),
                    _issue("history/b.txt", severity="error"),
                ],
            }
        },
    )
    out = lint_tool(
        tmp_path, mode="all", validators=["history"], severity_min="error", validator_runner=runner
    )
    assert out["issues_total_after_filter"] == 1
    assert out["issues"][0]["severity"] == "error"
    # counts stay pre-filter, same as lint checks
    assert out["counts"]["warning"] == 1
    assert out["counts"]["error"] == 1


# ---------------------------------------------------------------------------
# Runner-owned attribution bridge (issue #174): lint and validate must resolve
# through the same ValidatorRunner-owned IssueAttributor, with TTL-bounded
# staleness so files created or deleted between tool calls become visible.
# ---------------------------------------------------------------------------


def test_lint_resolves_through_the_runner_owned_attributor(mod_with_files, monkeypatch):
    def _poison(*args, **kwargs):
        raise AssertionError("lint bridge built a second attribution index")

    monkeypatch.setattr(lint_validators, "IssueAttributor", _poison)
    runner = FakeRunner(
        mod_root=mod_with_files,
        results={"events": {"ok": True, "issues": [_issue("Algeria.txt")]}},
    )
    entries, issues = run_validators_for_lint(
        runner,
        ["events"],
        staged_only=False,
        relevant_set={"events/Algeria.txt"},
        mod_root=mod_with_files,
    )
    assert entries[0]["total"] == 1
    assert issues[0]["file"] == "events/Algeria.txt"


def test_lint_attributor_costs_one_listing_per_ttl_across_calls(mod_with_files, monkeypatch):
    real = attribution_module._list_mod_files
    listings: list[int] = []

    def counting(mod_root, submod_root=None):
        listings.append(1)
        return real(mod_root, submod_root)

    monkeypatch.setattr(attribution_module, "_list_mod_files", counting)
    now = [10.0]
    monkeypatch.setattr(clock, "monotonic", lambda: now[0])
    runner = FakeRunner(
        mod_root=mod_with_files,
        results={"events": {"ok": True, "issues": [_issue("Algeria.txt")]}},
    )
    kwargs = {
        "staged_only": False,
        "relevant_set": {"events/Algeria.txt"},
        "mod_root": mod_with_files,
    }
    run_validators_for_lint(runner, ["events"], **kwargs)
    run_validators_for_lint(runner, ["events"], **kwargs)
    # Warm reuse across lint calls: a second index build would have shown up
    # as a second listing even without any TTL expiry.
    assert listings == [1]

    now[0] += 2.1
    run_validators_for_lint(runner, ["events"], **kwargs)
    assert listings == [1, 1]


def test_lint_attributor_uses_runner_submod_root(tmp_path):
    mod_root = tmp_path / "mod"
    submod_root = tmp_path / "submod"
    mod_root.mkdir()
    submod_root.mkdir()
    init_repo(submod_root)
    (submod_root / "events").mkdir()
    (submod_root / "events" / "Algeria.txt").write_text("x", encoding="utf-8")
    runner = FakeRunner(
        mod_root=mod_root,
        submod_root=submod_root,
        results={"events": {"ok": True, "issues": [_issue("Algeria.txt")]}},
    )
    entries, issues = run_validators_for_lint(
        runner,
        ["events"],
        staged_only=False,
        relevant_set={"events/Algeria.txt"},
        mod_root=mod_root,
    )
    assert entries[0]["total"] == 1
    assert issues[0]["file"] == "events/Algeria.txt"


def test_validate_files_resolves_new_untracked_bare_name_after_refresh(tmp_path, monkeypatch):
    init_repo(tmp_path)
    validation = tmp_path / "tools" / "validation"
    validation.mkdir(parents=True)
    (validation / "validate_events.py").write_text("class Validator: pass\n", encoding="utf-8")
    events = tmp_path / "events"
    events.mkdir()
    (events / "old.txt").write_text("x", encoding="utf-8")
    git(tmp_path, "add", "tools/validation/validate_events.py")
    git(tmp_path, "add", "events")
    now = [10.0]
    monkeypatch.setattr(clock, "monotonic", lambda: now[0])
    monkeypatch.setattr(
        runner_module,
        "_collect",
        lambda *args, **kwargs: {
            "ok": True,
            "issues": [_issue("new.txt", severity="warning")],
        },
    )
    runner = ValidatorRunner(tmp_path, mode="in_process")
    settings = Settings(mod_root=tmp_path, vanilla_path=None, cache_dir=tmp_path / "cache")
    # Warm the runner-owned attribution index through the normal validate API.
    first = validate_tool(settings, runner, validator="events", files=["events/old.txt"])
    assert first["ok"] is True

    (events / "new.txt").write_text("x", encoding="utf-8")
    now[0] += 2.1
    result = validate_tool(settings, runner, validator="events", files=["events/new.txt"])
    assert result["issues"][0]["file"] == "events/new.txt"


def test_lint_resolves_untracked_file_after_ttl_refresh(tmp_path, monkeypatch):
    init_repo(tmp_path)
    events = tmp_path / "events"
    events.mkdir()
    (events / "old.txt").write_text("x", encoding="utf-8")
    git(tmp_path, "add", "events")
    now = [10.0]
    monkeypatch.setattr(clock, "monotonic", lambda: now[0])
    results = {"events": {"ok": True, "issues": [_issue("old.txt")]}}
    runner = FakeRunner(mod_root=tmp_path, results=results)
    kwargs = {
        "staged_only": False,
        "relevant_set": {"events/old.txt", "events/new.txt"},
        "mod_root": tmp_path,
    }

    entries, issues = run_validators_for_lint(runner, ["events"], **kwargs)
    assert [i["file"] for i in issues] == ["events/old.txt"]

    # The agent creates a new event file between lint calls; the validator
    # reports its issue as a bare basename, which only resolves once the TTL
    # refresh picks the untracked file up.
    (events / "new.txt").write_text("x", encoding="utf-8")
    results["events"] = {"ok": True, "issues": [_issue("new.txt")]}
    entries, issues = run_validators_for_lint(runner, ["events"], **kwargs)
    assert entries[0].get("unattributed") == 1

    now[0] += 2.1
    entries, issues = run_validators_for_lint(runner, ["events"], **kwargs)
    assert entries[0]["total"] == 1
    assert [i["file"] for i in issues] == ["events/new.txt"]


# ---------------------------------------------------------------------------
# integration
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_lint_with_real_validator(real_mod_root, tmp_path):
    from md_mcp.validators import ValidatorRunner

    runner = ValidatorRunner(real_mod_root)
    out = lint_tool(
        real_mod_root,
        mode="all",
        checks=["mod_encoding"],
        validators=["cosmetic_tags"],
        counts_only=True,
        validator_runner=runner,
    )
    assert out["ok"] is True
    assert out["validators_run"] == ["cosmetic_tags"]
    assert any(c["name"] == "validator:cosmetic_tags" for c in out["checks"])


@pytest.mark.integration
def test_auto_map_validator_names_exist_upstream(real_mod_root):
    # Live routing follows a rename by itself. Only the local fallback map and the
    # scan prefixes go stale, which costs precision rather than breaking lint.
    available = {v.name for v in available_validators(real_mod_root)}
    missing = set(SCAN_PREFIXES) - available
    if missing:
        note_drift(f"SCAN_PREFIXES names validators upstream no longer has: {sorted(missing)}")


def test_equipment_variant_context_skips_a_path_when_git_fails(tmp_path, monkeypatch):
    import subprocess

    # Outside the context prefixes, so only a removed event call can flag it.
    path = "history/units/a.txt"
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).write_text("x = 1\n", encoding="utf-8")

    def git_exits(code):
        removed_call = b"-    country_event = { id = a.1 }\n"
        return lambda command, **kwargs: subprocess.CompletedProcess(
            command, code, stdout=removed_call, stderr=b""
        )

    monkeypatch.setattr(subprocess, "run", git_exits(0))
    assert lint_validators._equipment_variant_context_changed({path}, tmp_path) is True

    monkeypatch.setattr(subprocess, "run", git_exits(1))
    assert lint_validators._equipment_variant_context_changed({path}, tmp_path) is False


def test_equipment_variant_context_ignores_paths_outside_the_variant_trees():
    unrouted = {"archive/armor.txt", "history/units/a.yml"}

    assert lint_validators._equipment_variant_context_changed(unrouted, None) is False
