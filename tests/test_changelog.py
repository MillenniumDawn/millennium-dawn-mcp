"""Branch preflight checks use committed content and leave the working tree alone."""

from __future__ import annotations

import difflib
import subprocess
import sys
from pathlib import Path

import pytest

from md_mcp.tools.changelog import changelog_preflight
from md_mcp.util.response import BUDGET_BYTES, mcp_result_size
from tests.support.mod import git, init_repo

_BASE = "v2.0\nContent:\n - [ZED] Existing.\nv1.0\n - Older.\n"
_HEAD = "v2.0\nContent:\n - [ZED] Existing.\n - New\n - New.\nv1.0\n - Older.\n"


def _commit(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(root, "add", "--", *files)
    git(root, "commit", "-qm", "changes")
    assert not git(root, "status", "--porcelain")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "overlay"
    root.mkdir()
    init_repo(root)
    return root


@pytest.fixture
def checker(fake_mod_root):
    path = fake_mod_root / "tools/linting/check_changelog.py"
    path.parent.mkdir(exist_ok=True)
    path.write_text(
        r"""import re
VERSION_RE = re.compile(r'^v\d+\.\d+')
ENTRY_RE = re.compile(r'^\s*- ')
def top_version(lines):
    return lines[:lines.index('v1.0\n')] if 'v1.0\n' in lines else lines
def clean_entry(line):
    return line.strip().rstrip('.') + '.'
def clean_lines(lines):
    cleaned = [line.replace(' - New\n', ' - New.\n') for line in lines]
    return list(dict.fromkeys(cleaned)), cleaned[len(set(cleaned)):]
def order_lines(lines):
    return sorted(lines, key=lambda s: s.startswith(' - [ZED]'))
""",
        encoding="utf-8",
    )
    return fake_mod_root


def test_no_game_changes_or_changelog_required(repo):
    _commit(
        repo,
        {
            name: "x"
            for name in (
                "tools/test.py",
                "docs/test.mod",
                ".github/workflows/check.yml",
                ".claude/rules.md",
            )
        },
    )
    result = changelog_preflight(repo, base="HEAD~1")
    assert result["ok"] and not result["required"] and not result["changelog_changed"]
    assert not result["has_entry"] and not result["fix_would_change"]
    assert not changelog_preflight(repo, base="--stat")["ok"]


def test_restricted_paths_paged_without_losing_game_changes(repo):
    _commit(
        repo,
        {
            "gfx/interface/icon.dds": "x",
            "resources/readme.txt": "x",
            "localisation/german/test_l_german.yml": "x",
            "localisation/english/test_l_english.yml": "x",
            "common/unindexed/script.txt": "x",
        },
    )
    first = changelog_preflight(repo, base="HEAD~1", limit=1)
    assert first["required"] and not first["has_entry"] and first["game_files"] == 4
    assert first["flagged_paths"] == first["total"] == 2 and first["truncated"]
    assert first["items"][0]["kind"] == "non_english"
    second = changelog_preflight(repo, base="HEAD~1", limit=1, offset=1)
    assert second["items"] == [{"kind": "resources", "path": "resources/readme.txt"}]
    assert not second["truncated"]


def test_rename_out_of_game_folder_still_requires_an_entry(repo):
    _commit(repo, {"events/event.txt": "test"})
    git(repo, "mv", "events/event.txt", "notes.txt")
    git(repo, "commit", "-qm", "move")
    assert changelog_preflight(repo, base="HEAD~1")["required"]


def test_rename_within_game_counts_one_changed_file(repo):
    _commit(repo, {"events/old.txt": "test"})
    git(repo, "mv", "events/old.txt", "events/new.txt")
    git(repo, "commit", "-qm", "rename")
    assert changelog_preflight(repo, base="HEAD~1")["game_files"] == 1


def test_entries_that_only_the_base_has_are_not_the_branches(repo, checker):
    _commit(repo, {"Changelog.txt": _BASE})
    git(repo, "branch", "-M", "main")
    git(repo, "switch", "-qc", "feature")
    _commit(repo, {"README.md": "x"})
    git(repo, "switch", "-q", "main")
    _commit(repo, {"Changelog.txt": _HEAD, "events/test.txt": "update"})
    git(repo, "switch", "-q", "feature")

    result = changelog_preflight(checker, submod_root=repo)
    assert result["ok"] and not result["required"] and not result["changelog_changed"]
    assert not result["has_entry"] and result["game_files"] == 0

    _commit(repo, {"Changelog.txt": _BASE.replace("v1.0", " - Mine.\nv1.0")})
    result = changelog_preflight(checker, submod_root=repo)
    assert result["changelog_changed"] and result["current_entries"] == 1
    assert result["items"][0] == {"kind": "entry", "line": 4, "text": "- Mine."}


def test_preview_uses_committed_overlay_and_ignores_duplicate_entries(repo, checker):
    _commit(repo, {"Changelog.txt": _BASE})
    _commit(repo, {"Changelog.txt": _HEAD, "events/test.txt": "update"})
    path = repo / "Changelog.txt"
    path.write_text("uncommitted", encoding="utf-8")
    result = changelog_preflight(checker, submod_root=repo, base="HEAD~1")
    assert result["ok"] and result["required"] and result["changelog_changed"]
    assert result["has_entry"] and result["version"] == "v2.0"
    assert result["current_entries"] == 1 and result["misplaced_entries"] == 0
    assert result["fix_would_change"] and result["duplicates_removed"] == 1
    assert result["items"][0] == {"kind": "entry", "line": 4, "text": "- New"}
    assert any(item["kind"] == "fix" and item["text"] == "- - New" for item in result["items"])
    assert path.read_text(encoding="utf-8") == "uncommitted"
    assert not list((checker / "tools").rglob("*.pyc"))


@pytest.mark.parametrize("heading", ["v2.0\n", ""])
def test_wrong_version_or_missing_heading_does_not_satisfy_requirement(repo, checker, heading):
    _commit(repo, {"Changelog.txt": _BASE})
    text = heading + " - [ZED] Existing\n" + ("v1.0\n" if heading else "") + " - Misplaced.\n"
    _commit(repo, {"Changelog.txt": text, "events/a.txt": "x"})
    result = changelog_preflight(checker, submod_root=repo, base="HEAD~1")
    assert result["required"] and result["changelog_changed"] and not result["has_entry"]
    assert result["misplaced_entries"] == 1
    assert result["items"][0]["kind"] == "misplaced"


def test_preflight_handles_conflicts_and_missing_helper(repo):
    _commit(repo, {"Changelog.txt": "<<<<<<< HEAD\n"})
    result = changelog_preflight(repo, base="HEAD~1")
    assert not result["ok"] and "conflict markers" in result["error"]
    _commit(repo, {"Changelog.txt": _BASE})
    result = changelog_preflight(repo, base="HEAD~1")
    assert not result["ok"] and "check_changelog" in result["error"]


def test_new_changelog_budget_keeps_a_useful_prefix(repo, checker):
    text = "v2.0\n" + "".join(f" - Entry {i} {'x' * 200}.\n" for i in range(500))
    _commit(repo, {"Changelog.txt": text})
    result = changelog_preflight(checker, submod_root=repo, base="HEAD~1", limit=500)
    assert result["truncated"] and 0 < result["returned"] < result["total"] == 500
    assert result["current_entries"] == 500 and not result["fix_would_change"]
    assert mcp_result_size(result) <= BUDGET_BYTES


@pytest.mark.integration
def test_preview_matches_upstream_fix_on_a_disposable_copy(repo, real_mod_root):
    _commit(repo, {"Changelog.txt": _BASE})
    _commit(repo, {"Changelog.txt": _HEAD})
    result = changelog_preflight(real_mod_root, submod_root=repo, base="HEAD~1")
    assert result["ok"] and result["current_entries"] == result["duplicates_removed"] == 1
    copy = repo / "copy.txt"
    copy.write_text(_HEAD, encoding="utf-8")
    subprocess.run(
        [sys.executable, str(real_mod_root / "tools/merge_changelog.py"), "--fix", str(copy)],
        check=True,
        capture_output=True,
        timeout=15,
    )
    expected = difflib.unified_diff(
        _HEAD.splitlines(),
        copy.read_text(encoding="utf-8").splitlines(),
        "Changelog.txt",
        "Changelog.txt",
        n=0,
        lineterm="",
    )
    assert [item["text"] for item in result["items"] if item["kind"] == "fix"] == list(expected)
    assert (repo / "Changelog.txt").read_text(encoding="utf-8") == _HEAD
