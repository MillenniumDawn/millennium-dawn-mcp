"""`UpstreamModules`: per-mod-root imports of the mod's bare-named `tools/` modules."""

from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

from md_mcp.tools import lint_fixers, standardize_tools
from md_mcp.tools.lint_fixers import fix_lint_tool
from md_mcp.tools.standardize_tools import standardize_tool
from md_mcp.util.upstream_modules import UpstreamModules

_NAMES = ("md_test_core", "md_test_helper")
_TOUCHED = (*_NAMES, *lint_fixers._UPSTREAM_MODULES, *standardize_tools._UPSTREAM_MODULES)


@pytest.fixture(autouse=True)
def _restore_import_state():
    saved_path = sys.path.copy()
    saved_modules = {name: sys.modules.get(name) for name in _TOUCHED}
    yield
    lint_fixers._UPSTREAM.reset()
    standardize_tools._UPSTREAM.reset()
    sys.path[:] = saved_path
    for name, module in saved_modules.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


def _plant(root: Path, marker: str) -> Path:
    """A `tools/` tree whose subdir module imports a sibling one level up, by bare name."""
    sub = root / "tools" / "sub"
    sub.mkdir(parents=True)
    (root / "tools" / "md_test_helper.py").write_text(f"MARKER = {marker!r}\n", encoding="utf-8")
    (sub / "md_test_core.py").write_text(
        "import md_test_helper\n\nMARKER = md_test_helper.MARKER\n", encoding="utf-8"
    )
    return root


def test_load_puts_the_root_first_on_sys_path_and_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    root = _plant(tmp_path / "mod", "one")
    upstream = UpstreamModules("sub", _NAMES)

    modules = upstream.load(root, ["md_test_core"])

    assert modules["md_test_core"].MARKER == "one"
    assert not list(root.rglob("*.pyc"))
    assert sys.dont_write_bytecode is False
    assert sys.path[:2] == [str(root.resolve() / "tools" / "sub"), str(root.resolve() / "tools")]
    assert upstream.load(root, ["md_test_core"])["md_test_core"] is modules["md_test_core"]
    assert sys.path.count(str(root.resolve() / "tools")) == 1


def test_load_accumulates_modules_for_one_root(tmp_path):
    root = _plant(tmp_path / "mod", "one")
    upstream = UpstreamModules("sub", _NAMES)

    upstream.load(root, ["md_test_core"])
    modules = upstream.load(root, ["md_test_helper"])

    assert set(modules) == {"md_test_core", "md_test_helper"}


def test_root_switch_drops_the_old_root_and_reimports(tmp_path):
    first = _plant(tmp_path / "first", "one")
    second = _plant(tmp_path / "second", "two")
    upstream = UpstreamModules("sub", _NAMES)

    assert upstream.load(first, ["md_test_core"])["md_test_core"].MARKER == "one"
    assert upstream.load(second, ["md_test_core"])["md_test_core"].MARKER == "two"

    assert str(first.resolve() / "tools") not in sys.path
    assert str(first.resolve() / "tools" / "sub") not in sys.path


def test_switch_between_loaders_retires_unlisted_helpers_and_script_paths(tmp_path):
    first = _plant(tmp_path / "first", "one")
    second = _plant(tmp_path / "second", "two")
    a = UpstreamModules("sub", ("md_test_core",))
    b = UpstreamModules("sub", ("md_test_core",))
    original = a.load(first, ["md_test_core"])["md_test_core"]
    extra = str(first.resolve() / "tools" / "sub" / ".." / "linting")
    sys.path.insert(0, extra)

    assert b.load(second, ["md_test_core"])["md_test_core"].MARKER == "two"
    assert extra not in sys.path
    b.load(first, ["md_test_helper"])
    reloaded = a.load(first, ["md_test_core"])["md_test_core"]
    assert reloaded is not original
    assert reloaded.MARKER == "one"


def test_root_without_the_modules_fails_instead_of_reusing_another_root(tmp_path):
    root = _plant(tmp_path / "mod", "one")
    upstream = UpstreamModules("sub", _NAMES)
    upstream.load(root, ["md_test_core"])

    with pytest.raises(ImportError):
        upstream.load(tmp_path / "empty", ["md_test_core"])


def test_one_loader_cannot_fall_through_to_another_loaders_root(tmp_path):
    realish_root = _plant(tmp_path / "realish", "realish")
    missing_root = tmp_path / "missing"
    (missing_root / "tools" / "sub").mkdir(parents=True)
    first = UpstreamModules("sub", _NAMES)
    second = UpstreamModules("sub", _NAMES)
    first.load(realish_root, ["md_test_core"])
    try:
        with pytest.raises(ModuleNotFoundError, match="md_test_core"):
            second.load(missing_root, ["md_test_core"])
    finally:
        first.reset()
        second.reset()


def test_reset_removes_path_entries_and_owned_modules(tmp_path):
    root = _plant(tmp_path / "mod", "one")
    upstream = UpstreamModules("sub", _NAMES)
    upstream.load(root, ["md_test_core"])

    upstream.reset()

    assert str(root.resolve() / "tools") not in sys.path
    assert not set(_NAMES) & set(sys.modules)


def test_a_reset_waits_for_another_owners_import(tmp_path, monkeypatch):
    """Two loaders own one bare name; a reset must not pop it from under an import."""
    started, release = threading.Event(), threading.Event()
    monkeypatch.setattr(sys, "md_test_gate", (started, release), raising=False)
    monkeypatch.delitem(sys.modules, "md_test_slow", raising=False)
    root = tmp_path / "mod"
    (root / "tools" / "sub").mkdir(parents=True)
    (root / "tools" / "md_test_slow.py").write_text(
        "import sys\n\nstarted, release = sys.md_test_gate\nstarted.set()\nrelease.wait(5)\n",
        encoding="utf-8",
    )
    importer = UpstreamModules("sub", ("md_test_slow",))
    other = UpstreamModules("sub", ("md_test_slow",))
    outcome: list[object] = []

    def load() -> None:
        try:
            outcome.append(importer.load(root, ["md_test_slow"])["md_test_slow"])
        except Exception as exc:
            outcome.append(exc)

    loading = threading.Thread(target=load)
    loading.start()
    assert started.wait(5)
    resetting = threading.Thread(target=other.reset)
    resetting.start()
    resetting.join(0.2)
    release.set()
    loading.join(5)
    resetting.join(5)
    importer.reset()

    assert len(outcome) == 1 and not isinstance(outcome[0], Exception), outcome


def test_fix_lint_and_standardize_share_one_mod_root(tmp_path):
    """Both tools put `<mod>/tools` on sys.path; each must keep working after the other."""
    tools = tmp_path / "tools"
    (tools / "linting").mkdir(parents=True)
    (tools / "standardization").mkdir()
    (tools / "shared_utils.py").write_text(
        "def strip_inline_comment(line):\n    return line\n", encoding="utf-8"
    )
    (tools / "linting" / "fix_styling.py").write_text(
        "import shared_utils\n\n\ndef fix_line(line):\n"
        "    return line.replace('XX', 'YY'), int('XX' in line)\n",
        encoding="utf-8",
    )
    (tools / "linting" / "check_common_mistakes.py").write_text(
        "import shared_utils\n\n\ndef _find_focus_log_mismatches(lines):\n    return []\n",
        encoding="utf-8",
    )
    (tools / "standardization" / "standardize_api.py").write_text(
        "import shared_utils\n\n\ndef standardize_text(kind, text, mod_root):\n"
        "    return text.upper()\n",
        encoding="utf-8",
    )

    assert fix_lint_tool(tmp_path, fixer="styling", content="XX\n")["txt"] == "YY\n"
    standardized = standardize_tool(tmp_path, content="focus\n", content_type="focus")
    assert standardized["txt"] == "FOCUS\n"
    log_ids = fix_lint_tool(
        tmp_path, fixer="log_ids", content="a\n", path="common/national_focus/x.txt"
    )
    assert log_ids["ok"] is True
    assert log_ids["changed"] is False
    assert fix_lint_tool(tmp_path, fixer="styling", content="XX\n")["txt"] == "YY\n"
