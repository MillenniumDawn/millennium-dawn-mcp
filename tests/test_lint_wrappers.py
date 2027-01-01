"""Tests for the linting wrapper tools.

Each wrapper subprocesses a `Millennium-Dawn/tools/linting/*.py` script and
regex-parses its output. We don't depend on the real mod scripts here — we
write tiny stand-ins at the expected path that emit the same line format,
then assert the parser produces the right structured issues.
"""

from __future__ import annotations

import json
from typing import Any, cast

from md_mcp.tools import linting_tools
from md_mcp.tools.linting_tools import (
    lint_common_mistakes_tool,
    lint_mod_encoding_tool,
    review_branch_tool,
)
from md_mcp.util.response import (  # pyright: ignore[reportMissingImports]
    BUDGET_BYTES,
    mcp_result_size,
)
from tests.support.upstream import make_script

# ---------------------------------------------------------------------------
# Signature guards
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# review_branch
# ---------------------------------------------------------------------------


def test_changed_files_uses_submod_worktree_cwd(tmp_path, monkeypatch):
    submod = tmp_path / "submod"
    submod.mkdir()
    calls = []

    class _Result:
        returncode = 0
        stdout = b" M common/overlay.txt\0"

    def fake_run(*args, **kwargs):
        calls.append(kwargs["cwd"])
        return _Result()

    monkeypatch.setattr(vars(linting_tools)["subprocess"], "run", fake_run)
    assert linting_tools._changed_files(tmp_path, **{"submod_root": submod}) == [
        "common/overlay.txt"
    ]
    assert calls == [str(submod)]


def test_review_branch_uses_submod_worktree_cwd(tmp_path):
    submod = tmp_path / "submod"
    submod.mkdir()
    make_script(
        tmp_path,
        "tools/analysis/review_branch.py",
        "import os\nprint(os.getcwd())\n",
    )

    call_review_branch = cast(Any, review_branch_tool)
    out = call_review_branch(tmp_path, submod_root=submod)

    assert out["ok"] is True
    assert out["report"].strip() == str(submod)


def test_review_branch_clips_report_by_utf8_bytes(tmp_path):
    make_script(
        tmp_path,
        "tools/analysis/review_branch.py",
        'print("€" * 50_000)\n',
    )

    out = review_branch_tool(tmp_path, base="develop")

    assert out["ok"] is True
    assert out["base"] == "develop"
    assert out["exit_code"] == 0
    assert out["stderr"] == ""
    assert out["report_truncated"] is True
    assert out["report_bytes"] > out["report_returned_bytes"]
    assert len(out["report"].encode("utf-8")) == out["report_returned_bytes"]
    assert len(json.dumps(out, ensure_ascii=False).encode("utf-8")) <= BUDGET_BYTES


def test_review_branch_failure_path_is_budget_guarded(tmp_path, monkeypatch):
    monkeypatch.setattr(
        linting_tools,
        "_run_script",
        lambda *args, **kwargs: (None, "x" * 200_000),
    )

    out = review_branch_tool(tmp_path, base="develop")

    assert out["ok"] is False
    assert out["base"] == "develop"
    assert out["exit_code"] is None
    assert out["stderr"] == ""
    assert len(json.dumps(out, ensure_ascii=False).encode("utf-8")) <= BUDGET_BYTES


def test_review_branch_unknown_base_is_not_ok(tmp_path):
    make_script(
        tmp_path,
        "tools/analysis/review_branch.py",
        "import sys\nprint(\"error: unknown base ref 'nope'\", file=sys.stderr)\nsys.exit(1)\n",
    )

    out = review_branch_tool(tmp_path, base="nope")

    assert out["ok"] is False
    assert out["error"] == "error: unknown base ref 'nope'"
    assert out["exit_code"] == 1
    assert out["report"] == ""


def test_review_branch_offset_pages_the_whole_report(tmp_path):
    make_script(
        tmp_path,
        "tools/analysis/review_branch.py",
        'print("".join(f"line {i} €\\n" for i in range(30_000)), end="")\n',
    )
    expected = "".join(f"line {i} €\n" for i in range(30_000))

    pages, offset = [], 0
    while offset is not None:
        page = review_branch_tool(tmp_path, offset=offset)
        assert page["ok"] is True and page["report_offset"] == offset
        assert len(json.dumps(page, ensure_ascii=False).encode("utf-8")) <= BUDGET_BYTES
        pages.append(page["report"])
        offset = page["report_next_offset"]

    assert len(pages) > 1
    assert "".join(pages) == expected
    assert page["report_total_chars"] == len(expected)


def test_review_branch_pages_a_tab_heavy_diff_whole(tmp_path):
    # Tabs and newlines grow when JSON-escaped, so a page can pass the byte clip and
    # still be over budget.
    make_script(
        tmp_path,
        "tools/analysis/review_branch.py",
        'print("+\\t\\t\\t\\tfactor = 2\\n" * 10_000, end="")\n',
    )
    expected = "+\t\t\t\tfactor = 2\n" * 10_000
    clipped = review_branch_tool(tmp_path)
    assert clipped["report"] and clipped["report_truncated"] is True

    pages, offset = [], 0
    while offset is not None:
        page = review_branch_tool(tmp_path, offset=offset)
        assert mcp_result_size(page) <= BUDGET_BYTES
        assert page["report_returned_bytes"] == len(page["report"].encode("utf-8"))
        pages.append(page["report"])
        offset = page["report_next_offset"]

    assert "".join(pages) == expected


def test_review_branch_crash_keeps_the_exception_line(tmp_path):
    make_script(
        tmp_path,
        "tools/analysis/review_branch.py",
        "import sys\n"
        'sys.stderr.write("Traceback\\n" + "  frame\\n" * 1_000 + "ValueError: the cause\\n")\n'
        "sys.exit(1)\n",
    )

    out = review_branch_tool(tmp_path)

    assert out["ok"] is False
    assert out["error"].endswith("ValueError: the cause")
    assert len(out["error"]) <= 2_000


def test_review_branch_bad_offset_is_an_error(tmp_path):
    out = review_branch_tool(tmp_path, offset="next")
    assert out["ok"] is False
    assert out["error"] == "offset must be an integer, got 'next'"


# ---------------------------------------------------------------------------
# long file lists
# ---------------------------------------------------------------------------

# Reports every file it was given, with the number of files in that run.
_REPORT_ARGS = (
    "import sys\n"
    "for name in sys.argv[1:]:\n"
    '    print(f"{name}:1: one of {len(sys.argv) - 1}")\n'
    "sys.exit(1)\n"
)


def test_file_list_longer_than_a_windows_command_line_is_checked_whole(tmp_path):
    make_script(tmp_path, "tools/linting/check_common_mistakes.py", _REPORT_ARGS)
    files = [f"common/decisions/a decision file with a long name {n}.txt" for n in range(1_000)]

    out = lint_common_mistakes_tool(tmp_path, files=files)

    assert out["ok"] is True, out.get("error")
    assert [issue["file"] for issue in out["issues"]] == files
    assert out["exit_code"] == 1


def test_file_list_runs_in_parts_that_fit(tmp_path, monkeypatch):
    make_script(tmp_path, "tools/linting/check_common_mistakes.py", _REPORT_ARGS)
    monkeypatch.setattr(linting_tools, "_ARGS_LIMIT", 40)
    # "events/a.txt" takes 13 characters with its space, "events/a b.txt" 17 with its quotes.
    files = ["events/a.txt", "events/b.txt", "events/c.txt", "events/a b.txt", "events/d.txt"]
    files.append(f"events/{'x' * 60}.txt")

    out = lint_common_mistakes_tool(tmp_path, files=files)

    assert [(issue["file"], issue["message"]) for issue in out["issues"]] == [
        ("events/a.txt", "one of 3"),
        ("events/b.txt", "one of 3"),
        ("events/c.txt", "one of 3"),
        ("events/a b.txt", "one of 2"),
        ("events/d.txt", "one of 2"),
        (files[-1], "one of 1"),
    ]


def test_part_that_fails_fails_the_check(tmp_path, monkeypatch):
    make_script(
        tmp_path,
        "tools/linting/check_common_mistakes.py",
        "import sys\n"
        'print("events/a.txt:1: bad")\n'
        'sys.exit(1 if "events/a.txt" in sys.argv else 3)\n',
    )
    monkeypatch.setattr(linting_tools, "_ARGS_LIMIT", 15)

    assert lint_common_mistakes_tool(tmp_path, files=["events/a.txt"])["ok"] is True
    out = lint_common_mistakes_tool(tmp_path, files=["events/a.txt", "events/b.txt"])

    assert out["ok"] is False
    assert "unexpected code 3" in out["error"]


# ---------------------------------------------------------------------------
# lint_mod_encoding
# ---------------------------------------------------------------------------


def test_lint_mod_encoding_auto_discovers_mod_files(tmp_path):
    (tmp_path / "descriptor.mod").write_text('name = "x"\n', encoding="utf-8")
    make_script(
        tmp_path,
        "tools/linting/validate_mod_encoding.py",
        """import sys
for arg in sys.argv[1:]:
    print(f"{arg}: Valid UTF-8 encoding")
sys.exit(0)
""",
    )
    out = lint_mod_encoding_tool(tmp_path)
    assert out["ok"] is True
    assert out["checked"] >= 1
    assert out["total"] == 0  # no failures


def test_lint_mod_encoding_reports_invalid(tmp_path):
    (tmp_path / "descriptor.mod").write_text('name = "x"\n', encoding="utf-8")
    make_script(
        tmp_path,
        "tools/linting/validate_mod_encoding.py",
        """import sys
print("descriptor.mod: Invalid UTF-8 encoding - byte 0x80 at position 12", file=sys.stderr)
sys.exit(1)
""",
    )
    out = lint_mod_encoding_tool(tmp_path)
    assert out["ok"] is True
    assert out["total"] == 1
    issue = out["issues"][0]
    assert issue["file"] == "descriptor.mod"
    assert "Invalid UTF-8 encoding" in issue["message"]
    assert issue["severity"] == "error"


def test_lint_mod_encoding_missing_script(tmp_path):
    (tmp_path / "descriptor.mod").write_text('name = "x"\n', encoding="utf-8")
    out = lint_mod_encoding_tool(tmp_path)
    assert out["ok"] is False
    assert "validate_mod_encoding.py" in out["error"]


def test_lint_mod_encoding_no_files_skipped(tmp_path):
    """No .mod files found → skipped rather than running the script with empty args."""
    make_script(
        tmp_path,
        "tools/linting/validate_mod_encoding.py",
        "import sys\nsys.exit(0)\n",
    )
    out = lint_mod_encoding_tool(tmp_path)
    assert out["ok"] is True
    assert out["total"] == 0
    assert out["skipped"] == "no .mod files found"
    assert out["issues"] == []


def test_lint_mod_encoding_explicit_empty_files_skipped(tmp_path):
    """files=[] is an empty scope, same as discovering nothing."""
    make_script(
        tmp_path,
        "tools/linting/validate_mod_encoding.py",
        "import sys\nprint('should not run')\nsys.exit(1)\n",
    )
    out = lint_mod_encoding_tool(tmp_path, files=[])
    assert out["ok"] is True
    assert out["total"] == 0
    assert out["skipped"] == "no .mod files found"


# ---------------------------------------------------------------------------
# Budget guard
# ---------------------------------------------------------------------------


def test_lint_mod_encoding_caps_at_limit(tmp_path):
    # Generate 50 stub issues, ask for limit=10.
    (tmp_path / "descriptor.mod").write_text('name = "x"\n', encoding="utf-8")
    issues_block = "\n".join(
        f"f{i}.mod: Invalid UTF-8 encoding - byte 0x80 at position {i}" for i in range(1, 51)
    )
    make_script(
        tmp_path,
        "tools/linting/validate_mod_encoding.py",
        f"""import sys
print({issues_block!r}, file=sys.stderr)
sys.exit(1)
""",
    )
    out = lint_mod_encoding_tool(tmp_path, limit=10)
    assert out["ok"] is True
    assert out["total"] == 50
    assert out["returned"] == 10
    assert out["truncated"] is True
    assert len(out["issues"]) == 10


def test_lint_mod_encoding_discovers_overlay_first_and_skips_shadowed(tmp_path):
    base = tmp_path / "base"
    submod = tmp_path / "submod"
    (base / "descriptor.mod").parent.mkdir()
    submod.mkdir()
    (base / "descriptor.mod").write_text("x", encoding="utf-8")
    (base / "base_only.mod").write_text("x", encoding="utf-8")
    (submod / "descriptor.mod").write_text("x", encoding="utf-8")
    (submod / "overlay_only.mod").write_text("x", encoding="utf-8")
    make_script(
        base,
        "tools/linting/validate_mod_encoding.py",
        """import sys
from pathlib import Path
for arg in sys.argv[1:]:
    Path(arg).read_bytes()
    print(f"{arg}: Valid UTF-8 encoding")
""",
    )

    out = lint_mod_encoding_tool(base, submod_root=submod)

    assert out["ok"] is True
    assert out["checked"] == 3  # descriptor (overlay), overlay_only, base_only
    assert linting_tools._discover_mod_files(base, submod) == [
        "descriptor.mod",
        "overlay_only.mod",
        str(base / "base_only.mod"),
    ]
