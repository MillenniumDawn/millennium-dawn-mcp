"""Tests for the in-memory upstream standardization wrapper."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from md_mcp.tools import standardize_tools
from md_mcp.tools.standardize_tools import standardize_tool
from md_mcp.util.response import BUDGET_BYTES, mcp_result_size

CASES = [
    (
        "focus",
        (
            "focus_tree = { id = TST focus = { id = TST_root x = 0 y = 0 "
            "cost = 1 completion_reward = { add_political_power = 1 } } }\n"
        ),
    ),
    # Upstream is line-based and drops fields from one-line event, decision and
    # MIO blocks (#426), which the wrapper refuses, so these span lines.
    (
        "event",
        (
            "country_event = {\n\tid = TST.1\n\ttitle = TST.1.t\n\tdesc = TST.1.d\n"
            "\tis_triggered_only = yes\n\toption = {\n\t\tname = TST.1.a\n"
            "\t\tadd_political_power = 1\n\t}\n}\n"
        ),
    ),
    (
        "decision",
        (
            "TST_category = {\n\tTST_decision = {\n\t\tcost = 10\n"
            "\t\tcomplete_effect = { add_political_power = 1 }\n\t}\n}\n"
        ),
    ),
    (
        "idea",
        (
            "ideas = { country = { TST_idea = { allowed = { original_tag = TST } "
            "modifier = { stability_factor = 0.1 } } } }\n"
        ),
    ),
    ("mio", "TST_mio = {\n\tcategory = infantry_mio\n}\n"),
    ("technology", "technologies = { land_techs = { tech = { year = 1936 } } }\n"),
    (
        "history",
        "1936.1.1 = {\n\tset_variable = { var = TST value = 1 }\n}\n",
    ),
]


@pytest.mark.integration
@pytest.mark.parametrize(("kind", "text"), CASES)
def test_upstream_standardizer_round_trips(real_mod_root: Path, kind: str, text: str):
    api = standardize_tools._load_standardize_api(real_mod_root)
    expected = api.standardize_text(kind, text, str(real_mod_root))
    result = standardize_tool(real_mod_root, content=text, content_type=kind)

    assert result["ok"] is True
    assert result["kind"] == kind
    assert result["txt"] == (text if expected is None else expected)
    assert result["changed"] is (result["txt"] != text)
    assert not result["txt"].startswith("\ufeff")

    second_pass = api.standardize_text(kind, result["txt"], str(real_mod_root))
    assert (result["txt"] if second_pass is None else second_pass) == result["txt"]


@pytest.mark.integration
def test_path_input_detects_kind_and_does_not_write(
    real_mod_root: Path, tmp_path: Path, monkeypatch
):
    api = standardize_tools._load_standardize_api(real_mod_root)
    mod_root = tmp_path / "mod"
    source_path = mod_root / "common" / "national_focus" / "test.txt"
    source_path.parent.mkdir(parents=True)
    source_path.write_text(CASES[0][1], encoding="utf-8")
    original = source_path.read_bytes()
    monkeypatch.setattr(standardize_tools, "_load_standardize_api", lambda _root: api)

    result = standardize_tool(mod_root, path="common/national_focus/test.txt")

    expected = api.standardize_text("focus", original.decode("utf-8"), str(mod_root))
    assert result["ok"] is True
    assert result["kind"] == "focus"
    assert result["txt"] == (original.decode("utf-8") if expected is None else expected)
    assert source_path.read_bytes() == original

    unknown_path = mod_root / "misc" / "test.txt"
    unknown_path.parent.mkdir(parents=True)
    unknown_path.write_text("unrouted = { }\n", encoding="utf-8")
    unknown = standardize_tool(mod_root, path="misc/test.txt")
    assert unknown["ok"] is False
    assert "Could not detect" in unknown["error"]


def test_yml_path_detects_localisation_and_does_not_write(tmp_path: Path, monkeypatch):
    # Only the localisation core is planted — the .yml route must not need the
    # standardize_api router at all.
    _plant_localisation_core(tmp_path)
    monkeypatch.setattr(standardize_tools, "_load_standardize_api", _unreachable)
    rel = "localisation/english/test_l_english.yml"
    yml_path = tmp_path / rel
    yml_path.parent.mkdir(parents=True)
    text = 'l_english:\n tst_idea: "Idea"\n'
    yml_path.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
    original = yml_path.read_bytes()

    result = standardize_tool(tmp_path, path=rel)

    assert result["ok"] is True
    assert result["kind"] == "localisation"
    assert result["file"] == rel
    assert result["txt"] == text
    assert result["had_bom"] is True
    assert "BOM" in result["note"]
    assert result["changed"] is True
    assert result["categories"] == {"Ideas": 1}
    assert yml_path.read_bytes() == original


def test_rejects_missing_or_ambiguous_input(fake_mod_root: Path):
    assert standardize_tool(fake_mod_root)["ok"] is False
    assert standardize_tool(fake_mod_root, content="event")["ok"] is False
    assert standardize_tool(fake_mod_root, content="event", path="events/test.txt")["ok"] is False


def test_rejects_unsupported_content_type(fake_mod_root: Path):
    result = standardize_tool(fake_mod_root, content="key: value", content_type="bogus")

    assert result["ok"] is False
    assert "Unsupported content_type 'bogus'" in result["error"]
    # localisation joined the supported set, so it is listed instead of refused
    assert "history, localisation" in result["error"]
    assert "Localisation is not supported" not in result["error"]


def test_removes_bom_and_reports_change(fake_mod_root: Path, monkeypatch):
    monkeypatch.setattr(
        standardize_tools,
        "_load_standardize_api",
        lambda _root: SimpleNamespace(standardize_text=lambda _kind, text, _root: text),
    )

    result = standardize_tool(
        fake_mod_root,
        content="\ufeffcountry_event = { }\n",
        content_type="event",
    )

    assert result["ok"] is True
    assert result["txt"] == "country_event = { }\n"
    assert result["changed"] is True
    assert not result["txt"].startswith("\ufeff")


def test_clips_oversized_text_and_warns_not_to_write(fake_mod_root: Path, monkeypatch):
    oversized = "country_event = { }\n" + "x" * 120_000
    monkeypatch.setattr(
        standardize_tools,
        "_load_standardize_api",
        lambda _root: SimpleNamespace(standardize_text=lambda _kind, _text, _root: oversized),
    )

    result = standardize_tool(fake_mod_root, content="country_event = { }\n", content_type="event")

    assert result["ok"] is True
    assert result["txt_truncated"] is True
    assert "do NOT write clipped content back" in result["note"]
    assert len(json.dumps(result, ensure_ascii=False).encode("utf-8")) <= BUDGET_BYTES


def test_path_resolves_overlay_first_then_base(tmp_path: Path, monkeypatch):
    base = tmp_path / "base"
    submod = tmp_path / "submod"
    shadowed = "events/shadowed.txt"
    for root, rel, text in (
        (base, shadowed, "base\n"),
        (submod, shadowed, "overlay\n"),
        (base, "events/base_only.txt", "base only\n"),
        (submod, "events/overlay_only.txt", "overlay only\n"),
    ):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    monkeypatch.setattr(
        standardize_tools,
        "_load_standardize_api",
        lambda _root: SimpleNamespace(
            kind_for_path=lambda path: "event" if path.startswith("events/") else None,
            standardize_text=lambda _kind, text, _root: text.upper(),
        ),
    )

    def run(rel: str) -> dict:
        return standardize_tool(base, submod, path=rel)

    assert run(shadowed)["txt"] == "OVERLAY\n"
    assert run("events/overlay_only.txt")["txt"] == "OVERLAY ONLY\n"
    assert run("events/base_only.txt")["txt"] == "BASE ONLY\n"


@pytest.mark.integration
def test_localisation_path_mode_matches_upstream_cores(real_mod_root: Path):
    """Path mode reproduces upstream _parse_loc_file/_format_output with a
    bounded CATEGORY_CONFIG index and no reference set, and never writes."""
    rel = "localisation/english/0_energy_l_english.yml"
    source = real_mod_root / rel
    if not source.exists():
        pytest.skip(f"{rel} missing from this checkout")
    loc = standardize_tools._load_localisation_core(real_mod_root)
    index = standardize_tools._bounded_localisation_index(loc, real_mod_root)
    assert index == loc._build_index(real_mod_root, False)
    original = source.read_bytes()
    text = original.decode("utf-8-sig")

    result = standardize_tool(real_mod_root, path=rel)

    header, entries = loc._parse_loc_file(text)
    expected = loc._format_output(header, entries, index, source.stem, None)
    assert result["ok"] is True
    assert result["kind"] == "localisation"
    assert result["file"] == rel
    assert result["had_bom"] is True
    assert "BOM" in result["note"]
    assert result["txt"] == expected
    assert "\ufeff" not in result["txt"]
    assert result["categories"] == standardize_tools._localisation_categories(
        loc, entries, source.stem, index
    )
    assert source.read_bytes() == original, "the tool must never write"

    # Idempotent: re-standardizing the output changes nothing again.
    second = standardize_tool(real_mod_root, content=result["txt"], content_type="localisation")
    assert second["ok"] is True
    assert second["changed"] is False
    assert second["txt"] == result["txt"]
    assert second["categories"] == result["categories"]


@pytest.mark.integration
def test_localisation_comments_and_values_survive_round_trip(real_mod_root: Path):
    """A hand-built loc snippet: author/inline comments and values (including a
    trailing value comment) all survive, and a second pass is byte-identical
    (upstream idempotence)."""
    text = (
        "# Author(s): test\n"
        "l_english:\n"
        " # Inline comment\n"
        ' TST_idea_1: "First"\n'
        ' TST_idea_2: "Second" # trailing\n'
        ' TST.3.t: "Event title"\n'
    )

    result = standardize_tool(real_mod_root, content=text, content_type="localisation")

    assert result["ok"] is True
    for fragment in (
        "# Author(s): test",
        " # Inline comment",
        'TST_idea_1: "First"',
        'TST_idea_2: "Second" # trailing',
        'TST.3.t: "Event title"',
    ):
        assert fragment in result["txt"], fragment

    second = standardize_tool(real_mod_root, content=result["txt"], content_type="localisation")
    assert second["txt"] == result["txt"], "second pass must be a no-op"


# ---------------------------------------------------------------------------
# Unit-level coverage with a synthetic upstream API — the real one lives in a
# Millennium-Dawn checkout, so the loader and its error branches only run in
# the integration suite otherwise.
# ---------------------------------------------------------------------------

_FAKE_API_SOURCE = """
MARKER = "first"


def kind_for_path(path):
    return {
        "common/national_focus/test.txt": "focus",
        "events/test.txt": "event",
        "misc/test.txt": None,
    }.get(path)


def standardize_text(kind, text, mod_root):
    return text.upper() if kind == "focus" else None
"""

_FAKE_API_SOURCE_V2 = _FAKE_API_SOURCE.replace('MARKER = "first"', 'MARKER = "second"')

_FAKE_API_UNKNOWN_KIND_SOURCE = """
def kind_for_path(path):
    return "focus_tree"


def standardize_text(kind, text, mod_root):
    return None
"""

_FAKE_API_LOC_ON_TXT_SOURCE = """
def kind_for_path(path):
    return "localisation"


def standardize_text(kind, text, mod_root):
    return None
"""

_FAKE_LOCALISATION_CORE_SOURCE = r'''"""
Deterministic stand-in for upstream standardize_localisation's pure cores.
Only the pieces the wrapper calls are defined; behaviour mimics upstream's
parse-then-bucket contract so the wrapper's plumbing can be tested without a
Millennium-Dawn checkout.
"""


SECTION_ORDER = ["Ideas", "Other"]
CATEGORY_CONFIG = {"Ideas": (["common/ideas"], [r"^\t{2}(\w+)\s*=\s*\{"], False)}


class LocEntry:
    def __init__(self, comments, key, value=" "):
        self.leading_comments = comments
        self.key = key
        self.value = value


def _extract_tag(stem):
    return None


def _build_index(mod_root, verbose):
    return {"Ideas": {"tst_idea"}, "Other": set()}


def _parse_loc_file(content):
    header, entries = "", []
    for line in content.splitlines():
        if not header:
            if line.strip():
                header = line
            continue
        if line.strip() and ":" in line:
            key, value = line.strip().split(":", 1)
            entries.append(LocEntry([], key, value))
    return header, entries


def _find_category(key, index, references):
    if key in index["Ideas"]:
        return "Ideas"
    return "Other"


def _format_output(header, entries, index, file_stem, references):
    return "\n".join([header] + [f" {e.key}:{e.value}" for e in entries]) + "\n"
'''


def _plant_localisation_core(root: Path, source: str = _FAKE_LOCALISATION_CORE_SOURCE) -> None:
    api_dir = root / "tools" / "standardization"
    api_dir.mkdir(parents=True, exist_ok=True)
    (api_dir / "standardize_localisation.py").write_text(source, encoding="utf-8")
    ideas = root / "common" / "ideas"
    ideas.mkdir(parents=True, exist_ok=True)
    (ideas / "test.txt").write_text("\t\ttst_idea = { }\n", encoding="utf-8")


_FAKE_API_RAISING_SOURCE = """
def kind_for_path(path):
    return "focus"


def standardize_text(kind, text, mod_root):
    raise ValueError("upstream exploded")
"""


@pytest.fixture(autouse=True)
def _reset_upstream_loader_state():
    saved_path = sys.path.copy()
    saved_modules = {name: sys.modules.get(name) for name in standardize_tools._UPSTREAM_MODULES}
    yield
    standardize_tools._UPSTREAM.reset()
    sys.path[:] = saved_path
    for name, module in saved_modules.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


def _plant_api(root: Path, source: str = _FAKE_API_SOURCE) -> Path:
    api_dir = root / "tools" / "standardization"
    api_dir.mkdir(parents=True, exist_ok=True)
    (api_dir / "standardize_api.py").write_text(source, encoding="utf-8")
    return api_dir


def _unreachable(mod_root):
    raise AssertionError("standardize_api must not be loaded for the localisation route")


def test_loader_plants_sys_path_and_caches_per_root(tmp_path: Path):
    root_one = tmp_path / "mod_one"
    root_two = tmp_path / "mod_two"
    _plant_api(root_one, _FAKE_API_SOURCE)
    _plant_api(root_two, _FAKE_API_SOURCE_V2)

    first = standardize_tools._load_standardize_api(root_one)
    assert first.MARKER == "first"
    assert standardize_tools._load_standardize_api(root_one) is first

    second = standardize_tools._load_standardize_api(root_two)
    assert second is not first
    assert second.MARKER == "second"
    assert str(root_one.resolve() / "tools") not in sys.path
    assert str(root_two.resolve() / "tools" / "standardization") in sys.path


def test_content_mode_reports_missing_upstream_api(tmp_path: Path):
    result = standardize_tool(tmp_path, content="event", content_type="event")

    assert result["ok"] is False
    assert "Upstream standardization API not found" in result["error"]
    assert "tools/standardization" in result["error"]


def test_path_mode_reports_missing_upstream_api(tmp_path: Path):
    source = tmp_path / "common" / "national_focus" / "test.txt"
    source.parent.mkdir(parents=True)
    source.write_text("focus_tree = { }\n", encoding="utf-8")

    result = standardize_tool(tmp_path, path="common/national_focus/test.txt")

    assert result["ok"] is False
    assert "Upstream standardization API not found" in result["error"]


def test_loader_dedupes_preexisting_sys_path_entries(tmp_path: Path):
    root = tmp_path / "mod"
    _plant_api(root)
    tools_dir = str(root.resolve() / "tools")
    sys.path.insert(0, tools_dir)

    api = standardize_tools._load_standardize_api(root)

    assert api.MARKER == "first"
    assert sys.path.count(tools_dir) == 1


def test_path_mode_reports_path_validation_errors(tmp_path: Path):
    escape = standardize_tool(tmp_path, path="../evil.txt")
    assert escape["ok"] is False
    assert "outside" in escape["error"]

    missing = standardize_tool(tmp_path, path="events/missing.txt")
    assert missing["ok"] is False
    assert "not a regular file" in missing["error"]


def test_path_mode_reports_undetected_kind(tmp_path: Path):
    source = tmp_path / "misc" / "test.txt"
    source.parent.mkdir(parents=True)
    source.write_text("unrouted = { }\n", encoding="utf-8")
    _plant_api(tmp_path)

    result = standardize_tool(tmp_path, path="misc/test.txt")

    assert result["ok"] is False
    assert "Could not detect" in result["error"]


def test_path_mode_rejects_kind_outside_supported_set(tmp_path: Path):
    source = tmp_path / "common" / "national_focus" / "test.txt"
    source.parent.mkdir(parents=True)
    source.write_text("focus_tree = { }\n", encoding="utf-8")
    _plant_api(tmp_path, _FAKE_API_UNKNOWN_KIND_SOURCE)

    result = standardize_tool(tmp_path, path="common/national_focus/test.txt")

    assert result["ok"] is False
    assert "Could not detect a standardizer kind" in result["error"]


def test_path_mode_localisation_kind_requires_yml(tmp_path: Path):
    """An upstream router claiming localisation for a .txt path is refused —
    the localisation standardizer's inputs are localisation .yml files."""
    source = tmp_path / "misc" / "test.txt"
    source.parent.mkdir(parents=True)
    source.write_text("unrouted = { }\n", encoding="utf-8")
    _plant_api(tmp_path, _FAKE_API_LOC_ON_TXT_SOURCE)
    _plant_localisation_core(tmp_path)

    result = standardize_tool(tmp_path, path="misc/test.txt")

    assert result["ok"] is False
    assert ".yml" in result["error"]


def test_path_mode_reports_invalid_utf8(tmp_path: Path):
    source = tmp_path / "common" / "national_focus" / "test.txt"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"\xff\xfe focus_tree")
    _plant_api(tmp_path)

    result = standardize_tool(tmp_path, path="common/national_focus/test.txt")

    assert result["ok"] is False
    assert "Invalid UTF-8" in result["error"]


def test_path_mode_reports_unreadable_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    source = tmp_path / "common" / "national_focus" / "test.txt"
    source.parent.mkdir(parents=True)
    source.write_text("focus_tree = { }\n", encoding="utf-8")
    _plant_api(tmp_path)

    def unreadable(path: Path) -> bytes:
        assert path == source
        raise PermissionError("Permission denied")

    monkeypatch.setattr(Path, "read_bytes", unreadable)

    result = standardize_tool(tmp_path, path="common/national_focus/test.txt")

    assert result["ok"] is False
    assert "Permission denied" in result["error"]


def test_standardize_text_exception_surfaces(tmp_path: Path):
    _plant_api(tmp_path, _FAKE_API_RAISING_SOURCE)

    result = standardize_tool(
        tmp_path,
        content="focus_tree = { }\n",
        content_type="focus",
    )

    assert result["ok"] is False
    assert result["kind"] == "focus"
    assert "upstream exploded" in result["error"]


# ---------------------------------------------------------------------------
# Localisation (issue #136) — unit tests on the stand-in localisation core.
# ---------------------------------------------------------------------------


def test_localisation_content_mode_needs_only_the_localisation_core(tmp_path: Path, monkeypatch):
    _plant_localisation_core(tmp_path)
    monkeypatch.setattr(standardize_tools, "_load_standardize_api", _unreachable)

    result = standardize_tool(
        tmp_path,
        content='l_english:\n tst_idea: "Idea"\n',
        content_type="localisation",
    )

    assert result["ok"] is True
    assert result["kind"] == "localisation"
    assert result["txt"] == 'l_english:\n tst_idea: "Idea"\n'
    assert result["changed"] is False
    assert result["categories"] == {"Ideas": 1}
    assert "note" not in result


def test_localisation_reports_bom_and_keeps_values(tmp_path: Path):
    _plant_localisation_core(tmp_path)

    result = standardize_tool(
        tmp_path,
        content='\ufeffl_english:\n tst_idea: "Idea"\n # kept comment\n',
        content_type="localisation",
    )

    assert result["ok"] is True
    assert result["had_bom"] is True
    assert result["changed"] is True
    assert result["txt"].startswith("l_english:")
    assert not result["txt"].startswith("\ufeff")
    assert "BOM" in result["note"]


def test_localisation_preserves_author_comment_before_language_header(tmp_path: Path):
    _plant_localisation_core(tmp_path)
    text = '# Author(s): test\nl_english:\n tst_idea: "Idea"\n'

    result = standardize_tool(tmp_path, content=text, content_type="localisation")

    assert result["ok"] is True
    assert result["txt"].startswith("# Author(s): test\nl_english:")
    assert result["txt"].count("l_english:") == 1
    second = standardize_tool(tmp_path, content=result["txt"], content_type="localisation")
    assert second["txt"] == result["txt"]


@pytest.mark.parametrize("content", ["\n \n\n", "Not a header\n", "# Comment only\n"])
def test_localisation_rejects_input_without_a_header(tmp_path: Path, content):
    _plant_localisation_core(tmp_path)

    result = standardize_tool(tmp_path, content=content, content_type="localisation")

    assert result["ok"] is False
    assert result["kind"] == "localisation"
    assert "No language header found" in result["error"]


def test_localisation_content_mode_reports_missing_upstream_core(tmp_path: Path):
    # standardize_api is planted, localisation is not: localisation must fail
    # on its own module, not be caught by kind routing.
    _plant_api(tmp_path)

    result = standardize_tool(tmp_path, content="l_english:\n", content_type="localisation")

    assert result["ok"] is False
    assert "standardize_localisation" in result["error"]


def test_localisation_path_mode_reports_missing_upstream_core(tmp_path: Path):
    rel = "localisation/english/test_l_english.yml"
    (tmp_path / rel).parent.mkdir(parents=True)
    (tmp_path / rel).write_text("l_english:\n", encoding="utf-8")
    _plant_api(tmp_path)

    result = standardize_tool(tmp_path, path=rel)

    assert result["ok"] is False
    assert "standardize_localisation" in result["error"]


def test_localisation_path_mode_needs_only_the_localisation_core(tmp_path: Path, monkeypatch):
    _plant_localisation_core(tmp_path)
    monkeypatch.setattr(standardize_tools, "_load_standardize_api", _unreachable)
    rel = "localisation/english/test_l_english.yml"
    yml_path = tmp_path / rel
    yml_path.parent.mkdir(parents=True)
    text = "l_english:\n"
    # Bytes, not write_text: the no-change assertion needs LF on every platform.
    yml_path.write_bytes(text.encode("utf-8"))
    original = yml_path.read_bytes()

    result = standardize_tool(tmp_path, path=rel)

    assert result["ok"] is True
    assert result["kind"] == "localisation"
    assert result["file"] == rel
    assert result["txt"] == text
    assert result["changed"] is False
    assert result["categories"] == {}
    assert "note" not in result
    assert yml_path.read_bytes() == original, "the tool must never write"


def test_localisation_categories_use_submod_scripts_over_shadowed_base(tmp_path: Path):
    base = tmp_path / "base"
    submod = tmp_path / "submod"
    _plant_localisation_core(base)  # base common/ideas/test.txt defines tst_idea
    shadow = submod / "common" / "ideas" / "test.txt"
    shadow.parent.mkdir(parents=True)
    shadow.write_text("\t\tsub_idea = { }\n", encoding="utf-8")

    result = standardize_tool(
        base,
        submod,
        content='l_english:\n sub_idea: "Submod"\n tst_idea: "Shadowed"\n',
        content_type="localisation",
    )

    assert result["ok"] is True
    assert result["categories"] == {"Ideas": 1, "Other": 1}


def test_bounded_localisation_index_counts_a_shadowed_file_once(tmp_path: Path, monkeypatch):
    base = tmp_path / "base"
    submod = tmp_path / "submod"
    _plant_localisation_core(base)
    shadow = submod / "common" / "ideas" / "test.txt"
    shadow.parent.mkdir(parents=True)
    shadow.write_text("\t\tsub_idea = { }\n", encoding="utf-8")
    monkeypatch.setattr(standardize_tools, "_MAX_LOCALISATION_INDEX_FILES", 1)
    loc = standardize_tools._load_localisation_core(base)

    index = standardize_tools._bounded_localisation_index(loc, base, submod)

    assert index["Ideas"] == {"sub_idea"}


def test_bounded_localisation_index_fails_closed_at_file_limit(tmp_path: Path, monkeypatch):
    _plant_localisation_core(tmp_path)
    monkeypatch.setattr(standardize_tools, "_MAX_LOCALISATION_INDEX_FILES", 0)
    loc = standardize_tools._load_localisation_core(tmp_path)

    with pytest.raises(ValueError, match="exceeded 0 files"):
        standardize_tools._bounded_localisation_index(loc, tmp_path)

    monkeypatch.setattr(standardize_tools, "_MAX_LOCALISATION_INDEX_FILES", 5_000)
    monkeypatch.setattr(standardize_tools, "_MAX_LOCALISATION_INDEX_BYTES", 0)
    with pytest.raises(ValueError, match="exceeded 0 bytes"):
        standardize_tools._bounded_localisation_index(loc, tmp_path)


def test_localisation_clips_oversized_txt_and_warns(tmp_path: Path):
    _plant_localisation_core(tmp_path)

    result = standardize_tool(
        tmp_path,
        content="\ufeffl_english:\n" + ' tst_key: "value"\n' * 10_000,
        content_type="localisation",
    )

    assert result["ok"] is True
    assert result["kind"] == "localisation"
    assert result["txt_truncated"] is True
    assert "do NOT write clipped content back" in result["note"]
    assert "BOM" in result["note"]
    assert result["had_bom"] is True
    assert mcp_result_size(result) <= BUDGET_BYTES
    assert result["txt_next_offset"] == len(result["txt"])
    tail = standardize_tool(
        tmp_path,
        content='\ufeffl_english:\n tst_key: "é"\n',
        content_type="localisation",
        offset=len("l_english:\n"),
    )
    assert tail["txt"] == ' tst_key: "é"\n'
    assert tail["txt_next_offset"] is None
    assert tail["txt_truncated"] is True
    assert "BOM" in tail["note"] and "do NOT write" in tail["note"]


def test_bounded_localisation_index_skips_unreadable_files(tmp_path: Path, monkeypatch):
    _plant_localisation_core(tmp_path)
    loc = standardize_tools._load_localisation_core(tmp_path)

    def unreadable(*args, **kwargs):
        raise PermissionError("unreadable index source")

    monkeypatch.setattr(Path, "read_text", unreadable)

    index = standardize_tools._bounded_localisation_index(loc, tmp_path)
    assert all(not values for values in index.values())


@pytest.mark.integration
def test_localisation_content_round_trip_does_not_retain_path_anchor(real_mod_root: Path):
    text = 'l_english:\n BRA_focus_tree: "Brazil"\n BRA_2002_elections: "Election"\n'
    first = standardize_tools._standardize_localisation(
        real_mod_root, text, "MD_focus_BRA_l_english", False, None
    )
    assert first["ok"] is True
    assert first["txt"].index("BRA_focus_tree:") < first["txt"].index("BRA_2002_elections:")

    second = standardize_tool(real_mod_root, content=first["txt"], content_type="localisation")
    assert second["ok"] is True
    assert second["changed"] is True
    assert second["txt"].index("BRA_2002_elections:") < second["txt"].index("BRA_focus_tree:")

    third = standardize_tool(real_mod_root, content=second["txt"], content_type="localisation")
    assert third["ok"] is True
    assert third["changed"] is False
    assert third["txt"] == second["txt"]


def test_localisation_content_type_goes_to_localisation_core(tmp_path: Path):
    """content_type=localisation routes to the localisation core even with
    nothing planted, instead of failing on the standardize_api router."""
    result = standardize_tool(
        tmp_path,
        content='l_english:\n tst_idea: "Idea"\n',
        content_type="localisation",
    )

    assert result["ok"] is False
    assert "standardize_localisation" in result["error"]


def _stub_upstream(monkeypatch, output: str) -> None:
    monkeypatch.setattr(
        standardize_tools,
        "_load_standardize_api",
        lambda _root: SimpleNamespace(standardize_text=lambda _kind, _text, _root: output),
    )


def test_refuses_output_that_drops_fields(fake_mod_root: Path, monkeypatch):
    _stub_upstream(
        monkeypatch, "focus_tree = {\n\tfocus = {\n\t\tai_will_do = { base = 1 }\n\t}\n}\n"
    )

    result = standardize_tool(
        fake_mod_root,
        content="focus_tree = {\n\tfocus = { id = TST_a cost = 5 x = 1 y = 2 }\n}\n",
        content_type="focus",
    )

    assert result["ok"] is False
    assert "txt" not in result
    assert result["dropped_total"] == 4
    assert result["dropped_keys"] == [
        "focus_tree/focus/cost",
        "focus_tree/focus/id",
        "focus_tree/focus/x",
        "focus_tree/focus/y",
    ]


@pytest.mark.parametrize(
    ("before", "after", "missing"),
    [
        ("id = a id = b", "id = a id = { a }", "id"),
        ("add_ideas = a add_ideas = b", "add_ideas = a add_ideas = { a }", "add_ideas/b"),
        ("items = { { cost = 2 } }", "items = { { } }", "items/[]/cost"),
        ("items = { a b } items = { a }", "items = { a b } items = { }", "items/a"),
        (
            "if = { add_ideas = a } if = { add_ideas = a }",
            "if = { add_ideas = { a } } if = { }",
            "if/add_ideas/a",
        ),
        (
            "prerequisite = { focus = a } prerequisite = { focus = b }",
            "prerequisite = { focus = a focus = b }",
            "prerequisite",
        ),
    ],
)
def test_refuses_losses_hidden_by_other_entries(fake_mod_root, monkeypatch, before, after, missing):
    _stub_upstream(monkeypatch, after)
    result = standardize_tool(fake_mod_root, content=before, content_type="focus")

    assert result["ok"] is False
    assert "txt" not in result
    assert result["dropped_keys"] == [missing]


def test_refuses_changed_output_when_input_cannot_be_checked(fake_mod_root, monkeypatch):
    _stub_upstream(monkeypatch, "focus = { }")
    result = standardize_tool(fake_mod_root, content="focus = { id = TST_a", content_type="focus")

    assert result["ok"] is False
    assert "input" in result["error"]
    assert "txt" not in result


def test_bounds_dropped_key_diagnostics(fake_mod_root, monkeypatch):
    _stub_upstream(monkeypatch, "")
    text = "\n".join(f"field_{i}_{'x' * 3000} = yes" for i in range(25))
    result = standardize_tool(fake_mod_root, content=text, content_type="focus")

    assert result["ok"] is False
    assert "txt" not in result
    assert result["dropped_total"] == 25
    assert result["dropped_keys_truncated"] is True
    assert mcp_result_size(result) <= BUDGET_BYTES


def test_refuses_a_key_moved_to_another_block(fake_mod_root: Path, monkeypatch):
    _stub_upstream(
        monkeypatch,
        "TST_mio = {\n\tavailable = { has_tech = x }\n\ttrait = {\n\t\ttoken = t\n\t}\n}\n",
    )

    result = standardize_tool(
        fake_mod_root,
        content=(
            "TST_mio = {\n\ttrait = {\n\t\ttoken = t\n\t\tavailable = { has_tech = x }\n\t}\n}\n"
        ),
        content_type="mio",
    )

    assert result["ok"] is False
    assert result["dropped_keys"] == ["tst_mio/trait/available", "tst_mio/trait/available/has_tech"]


def test_refuses_output_that_no_longer_parses(fake_mod_root: Path, monkeypatch):
    _stub_upstream(monkeypatch, "country_event = {\n")

    result = standardize_tool(fake_mod_root, content="country_event = { }\n", content_type="event")

    assert result["ok"] is False
    assert result["dropped_keys"] == ["(standardized output no longer parses)"]


def test_allows_merging_sibling_effects_without_losing_statements(fake_mod_root, monkeypatch):
    _stub_upstream(monkeypatch, "focus = { completion_reward = { a = 1 b = 2 } }")
    result = standardize_tool(
        fake_mod_root,
        content="focus = { completion_reward = { a = 1 } completion_reward = { b = 2 } }",
        content_type="focus",
    )
    assert result["ok"] is True


@pytest.mark.parametrize(
    ("kind", "head", "block"),
    [
        ("focus", "focus = { id = a", 'completion_reward = { log = "x" }'),
        ("focus", "shared_focus = { id = a", "available = { }"),
        ("decision", "tst_decision = { cost = 1", 'complete_effect = { log = "x" }'),
        ("idea", "tst_idea = { cost = 1", 'on_add = { if = { limit = { } log = "x" } }'),
    ],
)
def test_allows_dropping_blocks_that_hold_only_logs(fake_mod_root, monkeypatch, kind, head, block):
    _stub_upstream(monkeypatch, f"{head} }}")
    result = standardize_tool(fake_mod_root, content=f"{head} {block} }}", content_type=kind)

    assert result["ok"] is True


@pytest.mark.parametrize(
    ("before", "after", "missing"),
    [
        (
            "random_list = { 80 = { } 20 = { add_stability = 0.1 } }",
            "random_list = { 20 = { add_stability = 0.1 } }",
            "random_list/80",
        ),
        (
            "country = { tst_a = { } tst_b = { cost = 1 } }",
            "country = { tst_b = { cost = 1 } }",
            "country/tst_a",
        ),
        (
            'country_event = { id = a.1 option = { log = "x" } }',
            "country_event = { id = a.1 }",
            "country_event/option",
        ),
        (
            "tst_decision = { cost = 1 available = { } }",
            "tst_decision = { cost = 1 }",
            "tst_decision/available",
        ),
    ],
)
def test_refuses_dropping_empty_blocks_that_matter(
    fake_mod_root, monkeypatch, before, after, missing
):
    _stub_upstream(monkeypatch, after)
    result = standardize_tool(fake_mod_root, content=before, content_type="event")

    assert result["ok"] is False
    assert result["dropped_keys"] == [missing]


def test_refuses_dropping_a_block_with_a_log_and_an_effect(fake_mod_root, monkeypatch):
    _stub_upstream(monkeypatch, "focus = { id = a }")
    result = standardize_tool(
        fake_mod_root,
        content='focus = { id = a completion_reward = { log = "x" add_stability = 0.1 } }',
        content_type="focus",
    )

    assert result["ok"] is False
    assert result["dropped_keys"] == [
        "focus/completion_reward",
        "focus/completion_reward/add_stability",
    ]


def test_allows_reordering_rewritten_logs_and_folded_lists(fake_mod_root: Path, monkeypatch):
    _stub_upstream(
        monkeypatch,
        (
            "1.1.1 = {\n\tadd_ideas = {\n\t\ta\n\t\tb\n\t}\n"
            '\ton_add = { log = "new" }\n\tcost = 2\n}\n'
        ),
    )

    result = standardize_tool(
        fake_mod_root,
        content=(
            '1.1.1 = {\n\tcost = 1\n\ton_add = { log = "old" }\n'
            "\tadd_ideas = { a a }\n\tadd_ideas = { a }\n\tadd_ideas = b\n}\n"
        ),
        content_type="history",
    )

    assert result["ok"] is True
    assert result["changed"] is True


@pytest.mark.parametrize("body", ["#" * 120_000, 'é\t"' * 12_000])
def test_pages_long_output_with_offset(fake_mod_root: Path, monkeypatch, body):
    oversized = "country_event = { }\n#" + body + "\n"
    _stub_upstream(monkeypatch, oversized)

    pages = []
    offset = 0
    while True:
        result = standardize_tool(
            fake_mod_root, content="country_event = { }\n", content_type="event", offset=offset
        )
        assert result["ok"] is True
        assert result["txt_offset"] == offset
        assert result["txt_total_chars"] == len(oversized)
        assert mcp_result_size(result) <= BUDGET_BYTES
        assert result["txt_truncated"] is True
        assert "do NOT write clipped content back" in result["note"]
        assert result["txt_bytes"] == len(oversized.encode())
        assert result["txt_returned_bytes"] == len(result["txt"].encode())
        assert result["txt"]
        pages.append(result["txt"])
        offset = result["txt_next_offset"]
        if offset is None:
            break
        assert offset == result["txt_offset"] + len(result["txt"])

    assert len(pages) > 1
    assert "".join(pages) == oversized
    assert "offset=" not in result.get("note", "")


def test_rejects_a_non_integer_offset(fake_mod_root: Path):
    result = standardize_tool(
        fake_mod_root, content="country_event = { }\n", content_type="event", offset="soon"
    )

    assert result == {"ok": False, "error": "offset must be an integer, got 'soon'"}
