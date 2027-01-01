"""Tests for the unified `lint` dispatcher + the secondary lint wrappers.

Strategy: write fake stand-in scripts at the expected paths and assert the
dispatcher routes correctly, parses each script's output flavour, aggregates
issues, and respects the `checks=[...]` / `severity_min=` / `limit=` /
`counts_only=` knobs.
"""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from md_mcp.tools import linting_tools
from md_mcp.tools.linting_tools import (
    _ALL_CHECKS,
    _changed_files,
    _staged_files,
    lint_loc_encoding_tool,
    lint_tool,
)
from md_mcp.util.response import BUDGET_BYTES
from tests.support.mod import git, init_repo
from tests.support.upstream import make_script, seed_all_scripts

# ---------------------------------------------------------------------------
# Secondary wrapper signatures + happy paths
# ---------------------------------------------------------------------------


def test_loc_encoding_parses_missing_bom(tmp_path):
    make_script(
        tmp_path,
        "tools/linting/validate_localization_encoding.py",
        """import sys
print("localisation/english/foo_l_english.yml: Missing UTF-8 BOM (required for HOI4 localization)")
sys.exit(1)
""",
    )
    out = lint_loc_encoding_tool(tmp_path)
    assert out["ok"] is True
    assert out["total"] == 1
    assert "Missing UTF-8 BOM" in out["issues"][0]["message"]
    assert out["issues"][0]["severity"] == "error"


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


def _scope(root, files):
    """Create the input files referenced by the stand-in scripts."""
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    return files


def test_lint_runs_every_script_check_when_validators_disabled(tmp_path):
    seed_all_scripts(tmp_path, {})
    (tmp_path / "descriptor.mod").write_text('name = "x"\n')
    out = lint_tool(tmp_path, mode="all", validators=[])
    assert out["ok"] is True
    # Every check ran with ok=true, even when there's no work.
    names = {c["name"] for c in out["checks"]}
    assert names == set(_ALL_CHECKS)
    assert out["counts"] == {"error": 0, "warning": 0, "info": 0}


def test_lint_rejects_unknown_check(tmp_path):
    seed_all_scripts(tmp_path, {})
    out = lint_tool(tmp_path, checks=["common_mistakes", "bogus"])
    assert out["ok"] is False
    assert "Unknown check(s)" in out["error"]


def test_lint_subset_only_runs_requested(tmp_path):
    seed_all_scripts(tmp_path, {})
    out = lint_tool(tmp_path, checks=["common_mistakes", "loc_encoding"], mode="all", validators=[])
    assert out["ok"] is True
    ran = {c["name"] for c in out["checks"]}
    assert ran == {"common_mistakes", "loc_encoding"}


def test_lint_changelog_reports_upstream_line_diagnostics(tmp_path):
    (tmp_path / "Changelog.txt").write_text(
        "v1.0\nCategory:\n- [USA] tagged\n- untagged later\n", encoding="utf-8"
    )
    make_script(
        tmp_path,
        "tools/linting/check_changelog.py",
        "def check_lines(lines):\n"
        "    return ['line 4: untagged entry must come before [USA] (line 3)']\n"
        "def order_lines(lines):\n    return lines\n",
    )

    out = lint_tool(tmp_path, files=["Changelog.txt"], checks=["changelog"], validators=[])

    assert out["ok"] is True
    assert out["checks_run"] == ["changelog"]
    assert out["issues_total_after_filter"] == 1
    assert out["issues"] == [
        {
            "file": "Changelog.txt",
            "line": 4,
            "message": "untagged entry must come before [USA] (line 3)",
            "severity": "warning",
            "check": "changelog",
        }
    ]


def test_lint_changelog_unloadable_checker_fails(tmp_path):
    (tmp_path / "Changelog.txt").write_text("v1.0\nCategory:\n- entry\n", encoding="utf-8")

    out = lint_tool(tmp_path, files=["Changelog.txt"], checks=["changelog"], validators=[])

    assert out["ok"] is False
    assert out["failed_checks"] == ["changelog"]
    (entry,) = [c for c in out["checks"] if c["name"] == "changelog"]
    assert entry["ok"] is False
    assert "check_changelog" in entry["error"]


def test_lint_changelog_invalid_utf8_fails(tmp_path):
    make_script(
        tmp_path,
        "tools/linting/check_changelog.py",
        "def check_lines(lines):\n    return []\ndef order_lines(lines):\n    return lines\n",
    )
    (tmp_path / "Changelog.txt").write_bytes(b"v1.0\n\xff\xfe broken bytes \n")

    out = lint_tool(tmp_path, files=["Changelog.txt"], checks=["changelog"], validators=[])

    assert out["ok"] is False
    assert out["failed_checks"] == ["changelog"]
    (entry,) = [c for c in out["checks"] if c["name"] == "changelog"]
    assert entry["ok"] is False
    assert "utf-8" in entry["error"]


def test_lint_changelog_unreadable_changelog_fails(tmp_path):
    import os

    if os.name == "nt" or os.geteuid() == 0:
        pytest.skip("Windows and root ignore read permissions")
    make_script(
        tmp_path,
        "tools/linting/check_changelog.py",
        "def check_lines(lines):\n    return []\ndef order_lines(lines):\n    return lines\n",
    )
    changelog = tmp_path / "Changelog.txt"
    changelog.write_text("v1.0\nCategory:\n- entry\n", encoding="utf-8")
    changelog.chmod(0o000)
    try:
        out = lint_tool(tmp_path, files=["Changelog.txt"], checks=["changelog"], validators=[])
    finally:
        changelog.chmod(0o644)

    assert out["ok"] is False
    assert out["failed_checks"] == ["changelog"]
    (entry,) = [c for c in out["checks"] if c["name"] == "changelog"]
    assert entry["ok"] is False
    assert "Permission denied" in entry["error"]


def test_lint_aggregates_issues_from_multiple_checks(tmp_path):
    seed_all_scripts(
        tmp_path,
        {
            "tools/linting/check_common_mistakes.py": """import sys
print("common/a.txt:1: is_in_faction = TAG is not valid")
sys.exit(1)
""",
            "tools/linting/validate_mod_encoding.py": """import sys
print("descriptor.mod: Invalid UTF-8 encoding - byte 0x80 at position 3", file=sys.stderr)
sys.exit(1)
""",
        },
    )
    out = lint_tool(
        tmp_path,
        checks=["common_mistakes", "mod_encoding"],
        files=_scope(tmp_path, ["common/a.txt", "descriptor.mod"]),
        validators=[],
    )
    assert out["ok"] is True
    assert out["counts"]["error"] == 1
    assert out["counts"]["warning"] == 1
    # Each issue is tagged with which check produced it.
    by_check = {i["check"] for i in out["issues"]}
    assert by_check == {"common_mistakes", "mod_encoding"}


def test_lint_severity_floor_filters_warnings(tmp_path):
    seed_all_scripts(
        tmp_path,
        {
            "tools/linting/check_common_mistakes.py": """import sys
print("common/a.txt:1: foo")
print("common/a.txt:2: bar")
sys.exit(1)
""",
            "tools/linting/validate_mod_encoding.py": """import sys
print("descriptor.mod: Invalid UTF-8 encoding - byte 0x80 at position 3", file=sys.stderr)
sys.exit(1)
""",
        },
    )
    out = lint_tool(
        tmp_path,
        checks=["common_mistakes", "mod_encoding"],
        files=_scope(tmp_path, ["common/a.txt", "descriptor.mod"]),
        severity_min="error",
        validators=[],
    )
    # Counts are pre-filter, issues are post-filter.
    assert out["counts"]["warning"] == 2
    assert out["counts"]["error"] == 1
    assert out["issues_total_after_filter"] == 1
    assert out["issues"][0]["severity"] == "error"


def test_lint_counts_only_omits_issues(tmp_path):
    seed_all_scripts(
        tmp_path,
        {
            "tools/linting/check_common_mistakes.py": """import sys
print("common/a.txt:1: foo")
sys.exit(1)
""",
        },
    )
    out = lint_tool(
        tmp_path,
        checks=["common_mistakes"],
        files=_scope(tmp_path, ["common/a.txt"]),
        counts_only=True,
        validators=[],
    )
    assert out["ok"] is True
    assert "issues" not in out
    assert out["counts"]["warning"] == 1


def test_lint_common_mistakes_reports_total_per_check(tmp_path):
    # lint_common_mistakes_tool returns its count as `count`; the dispatcher's
    # per-check summary reads `total`. Regression: total used to stay 0 even
    # when the check produced issues.
    seed_all_scripts(
        tmp_path,
        {
            "tools/linting/check_common_mistakes.py": """import sys
print("common/a.txt:1: foo")
sys.exit(1)
""",
        },
    )
    out = lint_tool(
        tmp_path,
        checks=["common_mistakes"],
        files=_scope(tmp_path, ["common/a.txt"]),
        validators=[],
    )
    cm = next(c for c in out["checks"] if c["name"] == "common_mistakes")
    assert cm["ok"] is True
    assert cm["total"] == 1


def test_lint_limit_truncates(tmp_path):
    body = "\n".join(f'print("common/a.txt:{i}: msg{i}")' for i in range(1, 21))
    seed_all_scripts(
        tmp_path,
        {
            "tools/linting/check_common_mistakes.py": f"import sys\n{body}\nsys.exit(1)\n",
        },
    )
    out = lint_tool(
        tmp_path,
        checks=["common_mistakes"],
        files=_scope(tmp_path, ["common/a.txt"]),
        limit=5,
        validators=[],
    )
    assert out["issues_total_after_filter"] == 20
    assert len(out["issues"]) == 5
    assert out["truncated"] is True


@pytest.mark.parametrize(
    ("check", "script", "file_pattern", "diagnostic"),
    [
        (
            "mod_encoding",
            "tools/linting/validate_mod_encoding.py",
            "descriptor_{i}.mod",
            "descriptor_{i}.mod: Invalid UTF-8 encoding - bad byte",
        ),
        (
            "loc_encoding",
            "tools/linting/validate_localization_encoding.py",
            "localisation/english/file_{i}_l_english.yml",
            "localisation/english/file_{i}_l_english.yml: Missing UTF-8 BOM",
        ),
    ],
)
def test_lint_preserves_complete_counts_when_check_wrapper_caps_diagnostics(
    tmp_path, check, script, file_pattern, diagnostic
):
    count = 225
    lines = "\n".join(f"print({diagnostic.format(i=i)!r})" for i in range(count))
    make_script(tmp_path, script, lines + "\n")

    out = lint_tool(
        tmp_path,
        files=_scope(tmp_path, [file_pattern.format(i=i) for i in range(count)]),
        checks=[check],
        validators=[],
        limit=500,
    )

    assert out["counts"]["error"] == count
    assert out["issues_total_after_filter"] == count
    assert len(out["issues"]) == 200
    assert out["truncated"] is True


@pytest.mark.parametrize(
    ("check", "script", "file_pattern", "diagnostic"),
    [
        (
            "mod_encoding",
            "tools/linting/validate_mod_encoding.py",
            "descriptor_{i}.mod",
            "descriptor_{i}.mod: Invalid UTF-8 encoding - bad byte",
        ),
        (
            "loc_encoding",
            "tools/linting/validate_localization_encoding.py",
            "localisation/english/file_{i}_l_english.yml",
            "localisation/english/file_{i}_l_english.yml: Missing UTF-8 BOM",
        ),
    ],
)
def test_lint_encoding_wrapper_caps_preserve_counts_and_respect_limit(
    tmp_path, check, script, file_pattern, diagnostic
):
    count = 225
    files = _scope(tmp_path, [file_pattern.format(i=i) for i in range(count)])
    body = "\n".join(f"print({diagnostic.format(i=i)!r})" for i in range(count))
    make_script(tmp_path, script, body + "\n")

    out = lint_tool(
        tmp_path,
        files=files,
        checks=[check],
        validators=[],
        limit=50,
    )

    assert out["counts"]["error"] == count
    assert out["issues_total_after_filter"] == count
    assert len(out["issues"]) == 50
    assert out["truncated"] is True


@pytest.mark.parametrize(
    ("check", "script", "file_pattern", "diagnostic"),
    [
        (
            "mod_encoding",
            "tools/linting/validate_mod_encoding.py",
            "descriptor_{i}.mod",
            "descriptor_{i}.mod: Invalid UTF-8 encoding - bad byte",
        ),
        (
            "loc_encoding",
            "tools/linting/validate_localization_encoding.py",
            "localisation/english/file_{i}_l_english.yml",
            "localisation/english/file_{i}_l_english.yml: Missing UTF-8 BOM",
        ),
    ],
)
def test_lint_encoding_wrapper_counts_only_preserves_complete_totals(
    tmp_path, check, script, file_pattern, diagnostic
):
    count = 225
    body = "\n".join(f"print({diagnostic.format(i=i)!r})" for i in range(count))
    make_script(tmp_path, script, body + "\n")

    out = lint_tool(
        tmp_path,
        files=_scope(tmp_path, [file_pattern.format(i=i) for i in range(count)]),
        checks=[check],
        validators=[],
        counts_only=True,
    )

    assert out["counts"]["error"] == count
    assert out["issues_total_after_filter"] == count
    assert "issues" not in out
    assert out["truncated"] is True


@pytest.mark.parametrize(
    ("check", "script", "file_pattern", "diagnostic", "sample_file"),
    [
        (
            "mod_encoding",
            "tools/linting/validate_mod_encoding.py",
            "descriptor_{i}.mod",
            "descriptor_{i}.mod: Invalid UTF-8 encoding - bad byte",
            "descriptor_0.mod",
        ),
        (
            "loc_encoding",
            "tools/linting/validate_localization_encoding.py",
            "localisation/english/file_{i}_l_english.yml",
            "localisation/english/file_{i}_l_english.yml: Missing UTF-8 BOM",
            "localisation/english/file_0_l_english.yml",
        ),
    ],
)
def test_lint_mixed_check_totals_include_wrapper_omissions(
    tmp_path, check, script, file_pattern, diagnostic, sample_file
):
    count = 225
    make_script(
        tmp_path,
        "tools/linting/check_common_mistakes.py",
        'print("common/example.txt:1: warning")\n',
    )
    body = "\n".join(f"print({diagnostic.format(i=i)!r})" for i in range(count))
    make_script(tmp_path, script, body + "\n")

    out = lint_tool(
        tmp_path,
        files=_scope(tmp_path, ["common/example.txt", sample_file]),
        checks=["common_mistakes", check],
        validators=[],
        limit=500,
    )

    assert out["counts"] == {"error": count, "warning": 1, "info": 0}
    assert out["issues_total_after_filter"] == count + 1
    assert len(out["issues"]) == 201
    assert out["truncated"] is True


def test_lint_encoding_wrapper_byte_budget_cut_preserves_counts(tmp_path):
    count = 225
    # The localization collector uses a fixed diagnostic message, so oversized
    # message suffixes are discarded. Put the payload in the parsed file path
    # instead: paths are retained, and this makes the wrapper's issue array
    # exceed its own JSON-byte budget before the dispatcher sees it.
    long_path = "localisation/english/" + ("x" * 600) + "_l_english.yml"
    paths = [long_path[: -len("_l_english.yml")] + f"_{i}_l_english.yml" for i in range(count)]
    body = "\n".join(f"print({f'{path}: Missing UTF-8 BOM'!r})" for path in paths)
    make_script(tmp_path, "tools/linting/validate_localization_encoding.py", body + "\n")

    wrapped = lint_loc_encoding_tool(tmp_path, limit=500)
    assert wrapped["total"] == count
    assert wrapped["size_truncated"] is True
    assert wrapped["returned"] == len(wrapped["issues"]) == count - wrapped["issues_dropped"] > 0
    assert wrapped["truncated"] is True

    out = lint_tool(
        tmp_path,
        mode="all",
        checks=["loc_encoding"],
        validators=[],
        limit=500,
    )

    assert out["counts"]["error"] == count
    assert out["issues_total_after_filter"] == count
    assert out["truncated"] is True
    assert out["issues"]
    assert [issue["file"] for issue in out["issues"]] == paths[: len(out["issues"])]
    assert len(json.dumps(out, ensure_ascii=False).encode("utf-8")) <= BUDGET_BYTES


def test_lint_per_check_failure_isolated(tmp_path):
    """One missing script doesn't bring down the rest of the run.

    In `mode=all` both checks always invoke (script-side auto-discovery).
    Delete one script and confirm the other still completes ok.
    """
    seed_all_scripts(tmp_path, {})
    (tmp_path / "tools" / "linting" / "check_common_mistakes.py").unlink()
    out = lint_tool(tmp_path, checks=["common_mistakes", "loc_encoding"], mode="all", validators=[])
    assert out["ok"] is False
    assert out["failed_checks"] == ["common_mistakes"]
    by_name = {c["name"]: c for c in out["checks"]}
    assert by_name["common_mistakes"]["ok"] is False
    assert by_name["loc_encoding"]["ok"] is True


@pytest.mark.parametrize(
    "check,script,files",
    [
        (
            "common_mistakes",
            "tools/linting/check_common_mistakes.py",
            ["common/x.txt"],
        ),
        (
            "mod_encoding",
            "tools/linting/validate_mod_encoding.py",
            ["descriptor.mod"],
        ),
        (
            "loc_encoding",
            "tools/linting/validate_localization_encoding.py",
            ["localisation/english/x_l_english.yml"],
        ),
    ],
)
def test_lint_script_crash_without_recognized_output_fails(tmp_path, check, script, files):
    _scope(tmp_path, files)
    seed_all_scripts(tmp_path, {script: "raise RuntimeError('synthetic crash')\n"})

    out = lint_tool(tmp_path, checks=[check], files=files, validators=[])

    assert out["ok"] is False
    assert out["failed_checks"] == [check]
    check_result = out["checks"][0]
    assert check_result["ok"] is False
    assert "crashed mid-run" in check_result["error"]
    assert "synthetic crash" in check_result["stderr_tail"]


@pytest.mark.parametrize(
    "check,script,files,diagnostic",
    [
        (
            "common_mistakes",
            "tools/linting/check_common_mistakes.py",
            ["common/x.txt"],
            'print("common/x.txt:1: parsed issue")',
        ),
        (
            "mod_encoding",
            "tools/linting/validate_mod_encoding.py",
            ["descriptor.mod"],
            'print("descriptor.mod: Invalid UTF-8 encoding - bad byte")',
        ),
        (
            "loc_encoding",
            "tools/linting/validate_localization_encoding.py",
            ["localisation/english/x_l_english.yml"],
            'print("localisation/english/x_l_english.yml: Missing UTF-8 BOM")',
        ),
    ],
)
def test_lint_unexpected_exit_code_fails_even_with_parsed_issue(
    tmp_path, check, script, files, diagnostic
):
    _scope(tmp_path, files)
    seed_all_scripts(tmp_path, {script: f"import sys\n{diagnostic}\nsys.exit(2)\n"})

    out = lint_tool(tmp_path, checks=[check], files=files, validators=[])

    assert out["ok"] is False
    assert out["failed_checks"] == [check]
    assert "unexpected code 2" in out["checks"][0]["error"]


def test_lint_negative_exit_code_is_a_failure(tmp_path, monkeypatch):
    seed_all_scripts(tmp_path, {})

    _scope(tmp_path, ["common/x.txt"])

    def killed(command, **kwargs):
        return subprocess.CompletedProcess(
            command,
            -9,
            stdout="common/x.txt:1: parsed issue\n",
            stderr="terminated\n",
        )

    monkeypatch.setattr("md_mcp.tools.linting_tools.run_in_group", killed)
    out = lint_tool(
        tmp_path,
        checks=["common_mistakes"],
        files=["common/x.txt"],
        validators=[],
    )

    assert out["ok"] is False
    assert out["failed_checks"] == ["common_mistakes"]
    assert "unexpected code -9" in out["checks"][0]["error"]


@pytest.mark.parametrize(
    "check,script,files,diagnostic",
    [
        (
            "common_mistakes",
            "tools/linting/check_common_mistakes.py",
            ["common/x.txt"],
            'print("common/x.txt:1: parsed issue")',
        ),
        (
            "mod_encoding",
            "tools/linting/validate_mod_encoding.py",
            ["descriptor.mod"],
            'print("descriptor.mod: Invalid UTF-8 encoding - bad byte")',
        ),
        (
            "loc_encoding",
            "tools/linting/validate_localization_encoding.py",
            ["localisation/english/x_l_english.yml"],
            'print("localisation/english/x_l_english.yml: Missing UTF-8 BOM")',
        ),
    ],
)
def test_lint_traceback_with_parsed_issue_is_a_failure(tmp_path, check, script, files, diagnostic):
    """Regression: exit 1 + a parseable issue used to read as success even when
    the script crashed mid-scan and the issues were partial."""
    _scope(tmp_path, files)
    seed_all_scripts(tmp_path, {script: f"import sys\n{diagnostic}\nraise RuntimeError('boom')\n"})

    out = lint_tool(tmp_path, checks=[check], files=files, validators=[])

    assert out["ok"] is False
    assert out["failed_checks"] == [check]
    check_result = out["checks"][0]
    assert check_result["ok"] is False
    assert "crashed mid-run" in check_result["error"]
    assert "boom" in check_result["stderr_tail"]
    assert not any(i["check"] == check for i in out.get("issues", []))


def test_lint_traceback_exit_0_is_a_failure(tmp_path, monkeypatch):
    """A script that prints a traceback but exits 0 still aborted its scan."""
    seed_all_scripts(tmp_path, {})

    _scope(tmp_path, ["common/x.txt"])

    def traced(command, **kwargs):
        return subprocess.CompletedProcess(
            command,
            0,
            stdout="common/x.txt:1: parsed issue\n",
            stderr='Traceback (most recent call last):\n  File "x", line 1\nRuntimeError: boom\n',
        )

    monkeypatch.setattr("md_mcp.tools.linting_tools.run_in_group", traced)
    out = lint_tool(
        tmp_path,
        checks=["common_mistakes"],
        files=["common/x.txt"],
        validators=[],
    )

    assert out["ok"] is False
    assert out["failed_checks"] == ["common_mistakes"]
    assert "crashed mid-run" in out["checks"][0]["error"]


# ---------------------------------------------------------------------------
# mode="changed" (the new default): staged + unstaged + untracked
# ---------------------------------------------------------------------------


def test_changed_files_picks_up_staged_unstaged_and_untracked(tmp_path):
    init_repo(tmp_path)

    # Modify the tracked file and stage it.
    (tmp_path / "baseline.txt").write_text("staged change\n")
    git(tmp_path, "add", "baseline.txt")

    # Edit it again — that delta is now unstaged.
    (tmp_path / "baseline.txt").write_text("staged + unstaged change\n")

    # Add a brand-new untracked file.
    (tmp_path / "new.txt").write_text("hi\n")

    found = set(_changed_files(tmp_path))
    assert found == {"baseline.txt", "new.txt"}


def test_changed_files_skips_deletions(tmp_path):
    init_repo(tmp_path)
    (tmp_path / "baseline.txt").unlink()
    removed: list[str] = []
    assert _changed_files(tmp_path, removed=removed) == []
    assert removed == ["baseline.txt"]


def test_changed_files_handles_renames(tmp_path):
    init_repo(tmp_path)
    git(tmp_path, "mv", "baseline.txt", "renamed.txt")
    removed: list[str] = []
    found = set(_changed_files(tmp_path, removed=removed))
    assert "renamed.txt" in found
    assert "baseline.txt" not in found
    assert removed == ["baseline.txt"]


@pytest.mark.parametrize(
    ("discover", "mode"),
    [(_changed_files, "changed"), (_staged_files, "staged")],
)
def test_git_scope_discovery_non_repo_reports_error(tmp_path, discover, mode):
    with pytest.raises(linting_tools.GitScopeError) as exc_info:
        discover(tmp_path)

    assert exc_info.value.as_dict()["mode"] == mode


def test_changed_files_non_ascii_paths_arrive_verbatim(tmp_path):
    """`-z` output is unquoted; without it git C-quotes `café.txt` into escapes."""
    init_repo(tmp_path)
    (tmp_path / "café.txt").write_text("x\n", encoding="utf-8")
    assert "café.txt" in _changed_files(tmp_path)


def test_staged_files_returns_index_only(tmp_path):
    init_repo(tmp_path)
    (tmp_path / "staged.txt").write_text("x\n")
    git(tmp_path, "add", "staged.txt")
    (tmp_path / "unstaged.txt").write_text("y\n")  # untracked, NOT staged
    assert _staged_files(tmp_path) == ["staged.txt"]


def test_staged_files_lists_both_sides_of_renames(tmp_path):
    init_repo(tmp_path)
    git(tmp_path, "mv", "baseline.txt", "renamed.txt")
    assert set(_staged_files(tmp_path)) == {"baseline.txt", "renamed.txt"}


def test_staged_files_splits_nul_delimited_output(tmp_path, monkeypatch):
    commands: list[list[str]] = []

    def nul_delimited_git(command, **kwargs):
        commands.append(command)
        stdout = "events/café.txt\0events/a\nb.txt\0\0".encode()
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr=b"")

    monkeypatch.setattr(subprocess, "run", nul_delimited_git)

    assert _staged_files(tmp_path) == ["events/café.txt", "events/a\nb.txt"]
    assert "-z" in commands[0]
    assert "--no-renames" in commands[0]


def test_staged_files_returns_unquoted_special_paths(tmp_path):
    """Default `core.quotePath` C-quotes non-ASCII and control characters without `-z`."""
    init_repo(tmp_path)
    git(tmp_path, "config", "core.quotePath", "true")
    names = ["events/café.txt", "events/with space.txt", "events/plain.txt"]
    if sys.platform != "win32":
        # Windows rejects control characters in filenames.
        names += ["events/with\ttab.txt", "events/with\nnewline.txt"]
    (tmp_path / "events").mkdir()
    for name in names:
        (tmp_path / name).write_text("x\n", encoding="utf-8")
        git(tmp_path, "add", "--", name)

    staged = _staged_files(tmp_path)

    assert sorted(staged) == sorted(names)
    assert not any('"' in path or "\\" in path for path in staged)


@pytest.mark.parametrize("discover", [_changed_files, _staged_files])
def test_git_scope_paths_decode_as_utf8_under_legacy_locale(tmp_path, monkeypatch, discover):
    """Windows before Python 3.15 decodes text-mode pipes with a legacy code page."""
    init_repo(tmp_path)
    (tmp_path / "events").mkdir()
    (tmp_path / "events" / "café.txt").write_text("x\n", encoding="utf-8")
    git(tmp_path, "add", "--", "events/café.txt")
    real_run = subprocess.run

    def cp1252_locale_run(command, **kwargs):
        if kwargs.get("text"):
            kwargs.setdefault("encoding", "cp1252")
        return real_run(command, **kwargs)

    monkeypatch.setattr(subprocess, "run", cp1252_locale_run)

    assert discover(tmp_path) == ["events/café.txt"]


def test_lint_default_mode_is_changed(tmp_path):
    """No `mode` arg → uses `changed`, which surfaces unstaged + untracked."""
    init_repo(tmp_path)
    seed_all_scripts(
        tmp_path,
        {
            "tools/linting/check_common_mistakes.py": """import sys
# Echo each arg back as a parseable issue line so the dispatcher captures it.
for f in sys.argv[1:]:
    if f.startswith("--"):
        continue
    print(f"{f}:1: saw arg")
sys.exit(0)
""",
        },
    )
    # Untracked .txt — should be picked up by `changed`.
    (tmp_path / "common").mkdir()
    (tmp_path / "common" / "new.txt").write_text("focus = { }\n")

    out = lint_tool(tmp_path, checks=["common_mistakes"], validators=[])  # no mode → default
    assert out["mode"] == "changed"
    files_in_issues = {i.get("file") for i in out["issues"]}
    assert "common/new.txt" in files_in_issues


@pytest.mark.parametrize("mode", ["changed", "staged"])
def test_lint_clean_git_scope_is_clean_run(tmp_path, mode):
    """A successful empty Git query is a valid no-op for both scoped modes."""
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    # Commit the stubs so the tree is genuinely clean.
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "stubs")
    out = lint_tool(tmp_path, mode=mode, validators=[])
    assert out["ok"] is True
    assert out["mode"] == mode
    assert out["counts"] == {"error": 0, "warning": 0, "info": 0}
    # Genuinely skipped, not "ran against whatever happened to be staged".
    assert all(c.get("skipped") == "no files in scope" for c in out["checks"])


@pytest.mark.parametrize("mode", ["changed", "staged"])
@pytest.mark.parametrize("failure", ["nonzero", "missing", "timeout"])
def test_lint_git_scope_failures_return_structured_error(tmp_path, monkeypatch, mode, failure):
    def failed_git(command, **kwargs):
        if failure == "nonzero":
            return subprocess.CompletedProcess(
                command,
                128,
                stdout="",
                stderr=("x" * 2_048) + ("é" * 600) + "fatal: café XY",
            )
        if failure == "missing":
            raise FileNotFoundError("git executable unavailable")
        timeout_stderr = ("é" * 600 + "fatal: café XY").encode("utf-8")
        raise subprocess.TimeoutExpired(command, timeout=15, stderr=timeout_stderr)

    monkeypatch.setattr(subprocess, "run", failed_git)

    out = lint_tool(tmp_path, mode=mode, checks=["common_mistakes"], validators=[])

    assert out["ok"] is False
    assert "Git" in out["error"]
    scope_error = out["scope_error"]
    assert scope_error["mode"] == mode
    assert scope_error["command"][0] == "git"
    if failure == "nonzero":
        assert scope_error["exit_code"] == 128
        assert scope_error["stderr_tail"].endswith("fatal: café XY")
        assert not scope_error["stderr_tail"].startswith("\ufffd")
        assert len(scope_error["stderr_tail"].encode("utf-8")) <= 1_000
    elif failure == "timeout":
        assert scope_error["exit_code"] is None
        assert scope_error["stderr_tail"].endswith("fatal: café XY")
        assert not scope_error["stderr_tail"].startswith("\ufffd")
        assert len(scope_error["stderr_tail"].encode("utf-8")) <= 1_000
    else:
        assert scope_error["exit_code"] is None
        assert scope_error["reason"]
    assert "no files in scope" not in repr(out)


def test_git_scope_stderr_tail_keeps_internal_invalid_bytes_visible():
    invalid_utf8 = b"fatal: " + b"\xff" + "café".encode("utf-8")
    tail = linting_tools._scope_text(invalid_utf8, 1_000, tail=True)
    leading_invalid = linting_tools._scope_text(b"\x80oops", 1_000, tail=True)

    assert tail == "fatal: \ufffdcafé"
    assert leading_invalid == "\ufffdoops"


@pytest.mark.parametrize("mode", ["changed", "staged"])
def test_lint_git_scope_undecodable_output_returns_structured_error(tmp_path, monkeypatch, mode):
    def latin1_git(command, **kwargs):
        stdout = b"A  events/caf\xe9.txt\0"
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr=b"")

    monkeypatch.setattr(subprocess, "run", latin1_git)

    out = lint_tool(tmp_path, mode=mode, checks=["common_mistakes"], validators=[])

    assert out["ok"] is False
    assert out["scope_error"]["mode"] == mode
    assert out["scope_error"]["exit_code"] == 0
    assert "UTF-8" in out["scope_error"]["reason"]


@pytest.mark.parametrize("mode", ["changed", "staged"])
@pytest.mark.parametrize("use_overlay", [False, True])
def test_git_scope_discovery_uses_selected_worktree_cwd(tmp_path, monkeypatch, mode, use_overlay):
    overlay = tmp_path / "overlay"
    overlay.mkdir()
    expected_cwd = overlay if use_overlay else tmp_path

    def successful_git(command, **kwargs):
        assert kwargs["cwd"] == str(expected_cwd)
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", successful_git)
    discover = _changed_files if mode == "changed" else _staged_files

    assert discover(tmp_path, overlay if use_overlay else None) == []


def test_lint_staged_mode_passes_non_ascii_path_to_checks(tmp_path, monkeypatch):
    init_repo(tmp_path)
    git(tmp_path, "config", "core.quotePath", "true")
    (tmp_path / "events").mkdir()
    (tmp_path / "events" / "café.txt").write_text("x\n", encoding="utf-8")
    git(tmp_path, "add", "--", "events/café.txt")
    received: list[list[str]] = []

    def record_files(mod_root, *, files, **kwargs):
        received.append(files)
        return {"ok": True, "total": 0, "issues": [], "exit_code": 0}

    monkeypatch.setattr(linting_tools, "lint_common_mistakes_tool", record_files)

    out = lint_tool(tmp_path, mode="staged", checks=["common_mistakes"], validators=[])

    assert out["ok"] is True
    assert received == [["events/café.txt"]]


@pytest.mark.parametrize(
    "scope_kwargs",
    [
        pytest.param({"files": ["common/a.txt"]}, id="explicit-files"),
        pytest.param({"mode": "all"}, id="all-files"),
    ],
)
def test_lint_explicit_and_all_modes_skip_git_discovery(tmp_path, monkeypatch, scope_kwargs):
    seed_all_scripts(tmp_path, {})

    _scope(tmp_path, scope_kwargs.get("files", []))

    def unexpected_discovery(*args, **kwargs):
        pytest.fail("explicit and all-file scopes must not invoke Git discovery")

    monkeypatch.setattr(linting_tools, "_changed_files", unexpected_discovery)
    monkeypatch.setattr(linting_tools, "_staged_files", unexpected_discovery)

    out = lint_tool(tmp_path, checks=["common_mistakes"], validators=[], **scope_kwargs)

    assert out["ok"] is True


def test_lint_rejects_an_entirely_missing_explicit_scope(tmp_path):
    from tests.test_lint_validators import FakeRunner

    runner = FakeRunner(names=["events"])
    out = lint_tool(
        tmp_path, files=["events/typo.txt"], validators=["events"], validator_runner=runner
    )
    assert out["ok"] is False
    assert out["missing"] == ["events/typo.txt"]
    assert out["error"]
    assert runner.calls == []
    assert all(check.get("skipped") for check in out["checks"])


def test_lint_reports_requested_files_that_do_not_exist(tmp_path):
    seed_all_scripts(
        tmp_path,
        {
            "tools/linting/check_common_mistakes.py": (
                "import sys\nassert 'events/typo.txt' not in sys.argv\n"
                "assert 'events/real.txt' in sys.argv\n"
            )
        },
    )
    (tmp_path / "events").mkdir()
    (tmp_path / "events" / "real.txt").write_text("", encoding="utf-8")

    out = lint_tool(
        tmp_path,
        files=["events/real.txt", "events/typo.txt"],
        checks=["common_mistakes"],
        validators=[],
    )

    assert out["ok"] is True
    assert out["missing"] == ["events/typo.txt"]


def test_lint_empty_files_scope_skips_every_check(tmp_path):
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    out = lint_tool(tmp_path, files=[], validators=[])
    assert out["ok"] is True
    assert out["mode"] == "files"
    assert all(c.get("skipped") == "no files in scope" for c in out["checks"])


@pytest.mark.parametrize("absolute", [False, True])
def test_lint_files_scope_normalises_paths(tmp_path, absolute):
    """Relative and contained absolute paths reach checkers in mod-relative form."""
    init_repo(tmp_path)
    seed_all_scripts(
        tmp_path,
        {
            "tools/linting/check_common_mistakes.py": """import sys
for f in sys.argv[1:]:
    if not f.startswith("--"):
        print(f"{f}:1: saw arg")
sys.exit(0)
""",
        },
    )
    (tmp_path / "common").mkdir()
    (tmp_path / "common" / "new.txt").write_text("x = 1\n")

    file = str(tmp_path / "common" / "new.txt") if absolute else "./common/new.txt"
    out = lint_tool(tmp_path, checks=["common_mistakes"], validators=[], files=[file])
    assert out["mode"] == "files"
    assert {i.get("file") for i in out["issues"]} == {"common/new.txt"}


def test_lint_rejects_absolute_path_outside_mod_root(tmp_path):
    out = lint_tool(tmp_path, files=[str(tmp_path.parent / "outside.txt")], validators=[])

    assert out["ok"] is False
    assert "outside the mod root" in out["error"]


def test_lint_rejects_absolute_symlink_escape(tmp_path):
    source = tmp_path / "common" / "escape.txt"
    source.parent.mkdir()
    source.symlink_to(tmp_path.parent / "outside.txt")

    out = lint_tool(tmp_path, files=[str(source)], validators=[])

    assert out["ok"] is False
    assert "outside the mod root" in out["error"]


def test_lint_common_mistakes_only_gets_script_txt_files(tmp_path):
    """Images, .gfx, loc, and .txt outside the script folders never reach the checker."""
    seed_all_scripts(
        tmp_path,
        {
            "tools/linting/check_common_mistakes.py": """import sys
for f in sys.argv[1:]:
    if not f.startswith("--"):
        print(f"{f}:1: saw arg")
sys.exit(0)
""",
        },
    )

    out = lint_tool(
        tmp_path,
        checks=["common_mistakes"],
        validators=[],
        files=_scope(
            tmp_path,
            [
                "common/a.txt",
                "events/b.txt",
                "interface/goals_shine.gfx",
                "gfx/flags/ISR.tga",
                "map/buildings.txt",
                "localisation/english/x_l_english.yml",
            ],
        ),
    )
    assert {i.get("file") for i in out["issues"]} == {"common/a.txt", "events/b.txt"}


def test_lint_non_script_scope_skips_common_mistakes(tmp_path):
    seed_all_scripts(tmp_path, {})
    out = lint_tool(
        tmp_path,
        checks=["common_mistakes"],
        validators=[],
        files=_scope(tmp_path, ["interface/goals_shine.gfx"]),
    )
    assert out["checks"][0]["skipped"] == "no files in scope"


def test_lint_invalid_mode_rejected(tmp_path):
    out = lint_tool(tmp_path, mode="bogus")
    assert out["ok"] is False
    assert "Invalid mode" in out["error"]


def test_lint_skips_mod_encoding_without_mod_files(tmp_path):
    """No .mod file in scope -> mod_encoding is skipped rather than auto-discovering."""
    init_repo(tmp_path)
    seed_all_scripts(tmp_path, {})
    (tmp_path / "descriptor.mod").write_text('name = "x"\n')
    loc = tmp_path / "localisation" / "english" / "x_l_english.yml"
    loc.parent.mkdir(parents=True)
    loc.write_text('l_english:\n x:0 "y"\n')

    out = lint_tool(tmp_path, files=["localisation/english/x_l_english.yml"], validators=[])
    me = next(c for c in out["checks"] if c["name"] == "mod_encoding")
    assert me["skipped"] == "no files in scope"
    assert me["total"] == 0


def test_lint_all_mode_skips_mod_encoding_without_mod_files(tmp_path):
    """mode=all on a tree with no .mod files -> mod_encoding is skipped, not failed."""
    seed_all_scripts(tmp_path, {})

    out = lint_tool(tmp_path, mode="all", validators=[], checks=["mod_encoding"])
    assert out["ok"] is True
    assert out["failed_checks"] == []
    me = next(c for c in out["checks"] if c["name"] == "mod_encoding")
    assert me["ok"] is True
    assert me["skipped"] == "no .mod files found"
    assert me["total"] == 0


@pytest.mark.parametrize("mode", ["changed", "staged"])
def test_overlay_git_scopes_include_deleted_files_without_validator_dispatch(tmp_path, mode):
    from tests.test_lint_validators import FakeRunner

    base = tmp_path / "base"
    overlay = tmp_path / "overlay"
    base.mkdir()
    overlay.mkdir()
    init_repo(overlay)
    (base / "events").mkdir()
    (base / "events" / "deleted.txt").write_text("base", encoding="utf-8")
    (overlay / "events").mkdir()
    path = overlay / "events" / "deleted.txt"
    path.write_text("overlay", encoding="utf-8")
    git(overlay, "add", "events/deleted.txt")
    git(overlay, "commit", "-qm", "add event")
    path.unlink()
    if mode == "staged":
        git(overlay, "add", "-u")
    runner = FakeRunner(names=["events"])
    out = lint_tool(
        base,
        submod_root=overlay,
        mode=mode,
        checks=["changelog"],
        validators=["events"],
        validator_runner=runner,
    )
    assert out["ok"] is False
    assert out["unsupported_overlay_files"] == ["events/deleted.txt"]
    assert out["failed_checks"] == ["validator:events"]
    assert runner.calls == []


def test_lint_full_tree_labels_validator_root_with_overlay(tmp_path):
    from tests.test_lint_validators import FakeRunner

    base = tmp_path / "base"
    overlay = tmp_path / "overlay"
    base.mkdir()
    overlay.mkdir()
    runner = FakeRunner(names=["events"])
    out = lint_tool(
        base,
        submod_root=overlay,
        mode="all",
        checks=["changelog"],
        validators=["events"],
        validator_runner=runner,
    )
    assert out["ok"] is True
    assert out["validator_root"] == "base"
    assert out["validators_run"] == ["events"]
    assert len(runner.calls) == 1


def test_lint_overlay_missing_scope_is_reported_unchecked(tmp_path):
    from tests.test_lint_validators import FakeRunner

    base = tmp_path / "base"
    overlay = tmp_path / "overlay"
    base.mkdir()
    overlay.mkdir()
    runner = FakeRunner(names=["events"])
    out = lint_tool(
        base,
        submod_root=overlay,
        files=["events/missing.txt"],
        checks=["changelog"],
        validators=["events"],
        validator_runner=runner,
    )
    assert out["ok"] is False
    assert out["unchecked_scope_files"] == ["events/missing.txt"]
    assert runner.calls == []


@pytest.mark.parametrize("mode", ["changed", "staged"])
def test_overlay_git_rename_does_not_dispatch_validators(tmp_path, mode):
    from tests.test_lint_validators import FakeRunner

    base, overlay = tmp_path / "base", tmp_path / "overlay"
    base.mkdir()
    overlay.mkdir()
    init_repo(overlay)
    (overlay / "events").mkdir()
    (overlay / "events" / "old.txt").write_text("overlay", encoding="utf-8")
    git(overlay, "add", "events/old.txt")
    git(overlay, "commit", "-qm", "add event")
    git(overlay, "mv", "events/old.txt", "events/new.txt")
    runner = FakeRunner(names=["events"])
    out = lint_tool(
        base,
        submod_root=overlay,
        mode=mode,
        checks=["changelog"],
        validators=["events"],
        validator_runner=runner,
    )
    assert out["ok"] is False
    assert set(out["unsupported_overlay_files"]) == {"events/old.txt", "events/new.txt"}
    assert runner.calls == []


def test_lint_overlay_scope_errors_stay_within_output_budget(tmp_path, monkeypatch):
    from tests.test_lint_validators import FakeRunner

    base, overlay = tmp_path / "base", tmp_path / "overlay"
    base.mkdir()
    overlay.mkdir()
    paths = [f"events/{i:05}-{'x' * 32}.txt" for i in range(5000)]
    monkeypatch.setattr(linting_tools, "_changed_files", lambda *args, **kwargs: paths)
    out = lint_tool(
        base,
        submod_root=overlay,
        checks=["changelog"],
        validators=["events"],
        validator_runner=FakeRunner(names=["events"]),
    )
    assert out["ok"] is False
    listed = out["unsupported_overlay_files"]
    assert out["unsupported_overlay_files_dropped"] == len(paths) - len(listed) > 0
    assert listed == paths[: len(listed)] != []
    assert len(json.dumps(out).encode("utf-8")) <= BUDGET_BYTES


def test_overlay_changed_deletion_of_non_script_blocks_explicit_validator(tmp_path):
    from tests.test_lint_validators import FakeRunner

    base, overlay = tmp_path / "base", tmp_path / "overlay"
    base.mkdir()
    overlay.mkdir()
    init_repo(overlay)
    (overlay / "localisation").mkdir()
    path = overlay / "localisation" / "example.yml"
    path.write_text("l_english:", encoding="utf-8")
    git(overlay, "add", "localisation/example.yml")
    git(overlay, "commit", "-qm", "add localisation")
    path.unlink()
    runner = FakeRunner(names=["events"])
    out = lint_tool(
        base,
        submod_root=overlay,
        mode="changed",
        checks=["changelog"],
        validators=["events"],
        validator_runner=runner,
    )
    assert out["ok"] is False
    assert out["unsupported_overlay_files"] == ["localisation/example.yml"]
    assert runner.calls == []
