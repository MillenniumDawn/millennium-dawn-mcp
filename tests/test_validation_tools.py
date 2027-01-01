"""Tests for the validate MCP tool's aggregation logic.

The tool runs every fast validator when no name is given; the run-all summary
must not report success while individual validators failed.
"""

from __future__ import annotations

import asyncio
import errno
import importlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, cast

import pytest
from mcp import ClientSession
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

from md_mcp.config import Settings
from md_mcp.tools import validation_tools
from md_mcp.tools.validation_tools import filter_and_cap, validate_list_tool, validate_tool
from md_mcp.util.response import BUDGET_BYTES, mcp_result_size
from md_mcp.validators import ValidatorRunner
from tests.support.mod import mod_settings
from tests.support.stdio import server_parameters
from tests.support.upstream import ISSUE_CLASS, plant_validator

_validate_tool_with_delta = cast(Callable[..., dict], validate_tool)

_GOOD = (
    ISSUE_CLASS
    + """
class Validator:
    TITLE = "Good"

    def __init__(self, mod_path, output_file=None, use_colors=True, staged_only=False, **kw):
        self._issues = []

    def run_all_validations(self):
        self._issues = [
            _Issue(severity="warning", category="fake", message="m1", file="events/a.txt", line=3),
            _Issue(severity="error", category="fake", message="m2"),
        ]
"""
)

_WARNING_ONLY = (
    ISSUE_CLASS
    + """
class Validator:
    TITLE = "WarnOnly"

    def __init__(self, mod_path, output_file=None, use_colors=True, staged_only=False, **kw):
        self._issues = []

    def run_all_validations(self):
        self._issues = [
            _Issue(severity="warning", category="fake", message="w1", file="events/a.txt", line=1),
            _Issue(severity="warning", category="fake", message="w2", file="events/a.txt", line=2),
        ]
"""
)

_BROKEN = "this is not valid python (\n"


def test_filter_and_cap_drops_issues_below_the_severity_floor():
    issues = [
        {"severity": "info", "msg": "i"},
        {"severity": "warning", "msg": "w"},
        {"severity": "error", "msg": "e"},
    ]
    kept, _, total = filter_and_cap(issues, severity_min="warning", limit=10)
    assert {i["severity"] for i in kept} == {"warning", "error"}
    assert total == 2


def test_filter_and_cap_limits_the_kept_issues():
    issues = [{"severity": "error"} for _ in range(20)]
    kept, truncated, total = filter_and_cap(issues, severity_min="info", limit=5)
    assert len(kept) == 5
    assert truncated is True
    assert total == 20


def test_validate_list_paginates_and_normalizes_bounds(fake_mod_root):
    for name in ("first", "second", "third"):
        plant_validator(fake_mod_root, name, _GOOD)

    result = validate_list_tool(mod_settings(fake_mod_root), limit="1.9", offset=1.9)

    assert result["total"] == 3
    assert result["returned"] == 1
    assert result["truncated"] is True
    assert result["validators"] == [
        {"name": "second", "title": "Good", "title_source": "scraped", "module": "validate_second"}
    ]


def test_validate_list_cuts_a_page_that_is_too_big(fake_mod_root, monkeypatch):
    class _Info:
        def __init__(self, name):
            self.name = name
            self.title = "x" * 100
            self.title_source = "derived"
            self.module_name = f"validate_{name}"

    infos = [_Info(f"validator_{i}") for i in range(2_000)]
    monkeypatch.setattr(validation_tools, "available_validators", lambda _: infos)

    result = validate_list_tool(mod_settings(fake_mod_root), limit=2_000)

    assert result["ok"] is True
    assert result["total"] == 2_000
    assert result["returned"] == len(result["validators"]) > 0
    assert result["truncated"] is True
    assert result["size_truncated"] is True
    assert result["validators_dropped"] == 2_000 - result["returned"]
    assert len(json.dumps(result).encode("utf-8")) <= BUDGET_BYTES


@pytest.mark.parametrize(("names", "offset"), [((), 0), (("first", "second", "third"), 3)])
def test_validate_list_empty_page_keeps_accurate_counts(fake_mod_root, names, offset):
    for name in names:
        plant_validator(fake_mod_root, name, _GOOD)

    result = validate_list_tool(mod_settings(fake_mod_root), offset=offset)

    assert result["ok"] is True
    assert result["total"] == len(names)
    assert result["returned"] == 0
    assert result["truncated"] is False
    assert result["validators"] == []
    assert "validators_dropped" not in result
    assert "size_truncated" not in result


async def _probe_validate_list_budget_stdio(mod_root: Path, cache_dir: Path) -> None:
    async with (
        stdio_client(server_parameters(mod_root, cache_dir)) as (read, write),
        ClientSession(read, write, read_timeout_seconds=10) as session,
    ):
        await session.initialize()
        result = await session.call_tool("validate_list", {"limit": 2})
        assert not result.is_error
        content = result.content[0]
        assert isinstance(content, TextContent)
        payload = json.loads(content.text)
        assert payload["ok"] is True
        assert payload["total"] == 2
        assert payload["returned"] == 0
        assert payload["truncated"] is True
        assert payload["validators_dropped"] == 2
        assert payload["size_truncated"] is True
        assert "validators" not in payload
        assert len(content.text.encode("utf-8")) <= BUDGET_BYTES


def test_validate_list_budget_metadata_survives_stdio(fake_mod_root, cache_dir):
    source = "TITLE = " + repr("x" * 60_000) + "\n"
    for name in ("large_first", "large_second"):
        plant_validator(fake_mod_root, name, source)
    asyncio.run(_probe_validate_list_budget_stdio(fake_mod_root, cache_dir))


def test_validate_default_skips_non_english_localisation(fake_mod_root):
    plant_validator(fake_mod_root, "french_probe", _GOOD)
    french_file = fake_mod_root / "localisation" / "french" / "probe_l_french.yml"
    french_file.parent.mkdir(parents=True)
    french_file.write_text("l_french:\n", encoding="utf-8")

    result = validate_tool(
        mod_settings(fake_mod_root),
        ValidatorRunner(fake_mod_root),
        files=["localisation/french/probe_l_french.yml"],
    )

    assert result["ok"] is True
    assert result["skipped_files"] == 1
    assert result["counts"] == {"error": 0, "warning": 0, "info": 0}
    assert result["issues"] == []


def test_validate_run_all_returns_all_missing_paths_before_dispatch(fake_mod_root, monkeypatch):
    runner = ValidatorRunner(fake_mod_root)

    def unexpected_run(*args, **kwargs):
        pytest.fail("missing scope paths must fail before validator dispatch")

    monkeypatch.setattr(runner, "run", unexpected_run)
    missing = ["events/missing_a.txt", "common/missing_b.txt"]
    result = validate_tool(
        mod_settings(fake_mod_root), runner, files=missing, delta=True, baseline=None
    )

    assert result == {
        "ok": False,
        "error": "scope file not found: events/missing_a.txt",
        "missing": missing,
    }


def test_validate_missing_non_english_localisation_fails_before_skip(fake_mod_root, monkeypatch):
    runner = ValidatorRunner(fake_mod_root)

    def unexpected_run(*args, **kwargs):
        pytest.fail("missing localization scope must fail before validator dispatch")

    monkeypatch.setattr(runner, "run", unexpected_run)
    path = "localisation/french/absent_l_french.yml"
    result = validate_tool(mod_settings(fake_mod_root), runner, files=[path])

    assert result == {
        "ok": False,
        "error": f"scope file not found: {path}",
        "missing": [path],
    }


def test_validate_scope_path_that_cannot_be_checked_is_reported_missing(fake_mod_root, monkeypatch):
    path = "events/test_events.txt"
    target = (fake_mod_root / path).resolve()
    original_exists = Path.exists

    def fail_target(candidate, **kwargs):
        if candidate == target:
            raise OSError(errno.ENAMETOOLONG, "File name too long")
        return original_exists(candidate, **kwargs)

    monkeypatch.setattr(Path, "exists", fail_target)
    result = validate_tool(
        mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root), files=[path]
    )

    assert result == {"ok": False, "error": f"scope file not found: {path}", "missing": [path]}


def test_scope_files_resolve_against_the_submod_then_the_base_mod(fake_mod_root, tmp_path):
    submod = tmp_path / "Submod"
    (submod / "events").mkdir(parents=True)
    (submod / "events" / "overlay.txt").write_text("x", encoding="utf-8")
    missing, overlay_files = validation_tools._classify_scope_files(
        fake_mod_root,
        submod,
        [
            "events/overlay.txt",
            "events\\test_events.txt",
            "events\\absent.txt",
            "../outside.txt",
            "events",
        ],
    )

    # A directory is not a scope file: it would match no input and report nothing.
    assert missing == ["events/absent.txt", "../outside.txt", "events"]
    assert overlay_files == ["events/overlay.txt"]


def test_validate_large_missing_scope_list_is_budgeted(fake_mod_root):
    runner = ValidatorRunner(fake_mod_root)
    files = [f"missing/{i:04}-{'x' * 24}.txt" for i in range(5_000)]

    result = validate_tool(mod_settings(fake_mod_root), runner, files=files)

    assert result["ok"] is False
    assert result["error"] == f"scope file not found: {files[0]}"
    kept = len(result["missing"])
    assert result["missing"] == files[:kept] != []
    assert result["missing_dropped"] == len(files) - kept
    assert result["size_truncated"] is True
    assert len(json.dumps(result).encode("utf-8")) <= BUDGET_BYTES


def test_validate_all_rejects_an_empty_default_suite(fake_mod_root):
    for name in ("unused_scripted", "standardization"):
        plant_validator(fake_mod_root, name, _GOOD)

    result = validate_tool(mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root))

    assert result["ok"] is False
    assert "validate_list" in result["error"]
    assert result["validators"] == []
    assert result["skipped_implicit"] == ["standardization"]
    assert "unused_scripted" in result["skipped_slow"]


def test_validate_all_ok_when_every_validator_ok(fake_mod_root):
    plant_validator(fake_mod_root, "good", _GOOD)
    result = validate_tool(mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root))
    assert result["ok"] is True
    assert len(result["validators"]) == 1
    entry = result["validators"][0]
    assert isinstance(entry["elapsed_s"], (int, float))
    assert entry["elapsed_s"] >= 0
    assert {k: v for k, v in entry.items() if k != "elapsed_s"} == {
        "name": "good",
        "title": "Good",
        "ok": True,
        "counts": {"error": 1, "warning": 1, "info": 0},
        "error": None,
    }
    assert result["counts"] == {"error": 1, "warning": 1, "info": 0}


def test_validate_failed_attempted_run_still_carries_elapsed_s(fake_mod_root):
    """A run that was attempted is timed even when it fails (#173)."""
    plant_validator(fake_mod_root, "broken", _BROKEN)
    result = validate_tool(
        mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root), validator="broken"
    )

    assert result["ok"] is False
    assert "SyntaxError" in result["error"]
    assert isinstance(result["elapsed_s"], (int, float))
    assert result["elapsed_s"] >= 0


def test_validate_all_preserves_attribution_counts_like_named_run(fake_mod_root):
    plant_validator(fake_mod_root, "good", _GOOD)

    class Runner:
        def run(self, name, **kwargs):
            assert name == "good"
            assert kwargs["files"] == ["events/test_events.txt"]
            return {
                "ok": True,
                "validator": name,
                "title": "Good",
                "issues": [{"severity": "warning", "message": "in scope"}],
                "counts": {"error": 0, "warning": 1, "info": 0},
                "unattributed": 17,
            }

    runner = cast(Any, Runner())
    named = validate_tool(
        mod_settings(fake_mod_root), runner, validator="good", files=["events/test_events.txt"]
    )
    run_all = validate_tool(mod_settings(fake_mod_root), runner, files=["events/test_events.txt"])

    assert named["unattributed"] == 17
    assert run_all["unattributed"] == named["unattributed"]
    assert run_all["validators"][0]["unattributed"] == named["unattributed"]
    # Unattributed findings are metadata, not guessed into the scoped issue list.
    assert run_all["issues"] == named["issues"]
    assert run_all["counts"] == named["counts"]


def test_validate_all_sums_zero_and_nonzero_attribution_counts(fake_mod_root):
    plant_validator(fake_mod_root, "empty_attribution", _GOOD)
    plant_validator(fake_mod_root, "unresolved", _GOOD)

    class Runner:
        def run(self, name, **kwargs):
            # Like the real runner, a zero count is left out of the result.
            return {
                "ok": True,
                "issues": [],
                "counts": {"error": 0, "warning": 0, "info": 0},
                **({} if name == "empty_attribution" else {"unattributed": 17}),
            }

    result = validate_tool(
        mod_settings(fake_mod_root),
        cast(Any, Runner()),
        files=["events/test_events.txt"],
        counts_only=True,
    )

    by_name = {entry["name"]: entry for entry in result["validators"]}
    assert "unattributed" not in by_name["empty_attribution"]
    assert by_name["unresolved"]["unattributed"] == 17
    assert result["unattributed"] == 17
    assert "issues" not in result
    assert result["counts"] == {"error": 0, "warning": 0, "info": 0}


def test_validate_all_delta_keeps_attribution_counts_outside_severity_totals(
    fake_mod_root, monkeypatch
):
    plant_validator(fake_mod_root, "unresolved", _GOOD)

    class Runner:
        def run(self, name, **kwargs):
            return {
                "ok": True,
                "issues": [{"severity": "warning", "message": "in scope"}],
                "counts": {"error": 0, "warning": 1, "info": 0},
                "unattributed": 17,
            }

    monkeypatch.setattr(validation_tools, "prepare_baseline", lambda *_: object())
    monkeypatch.setattr(
        validation_tools,
        "new_issue_dicts",
        lambda *_args, **_kwargs: SimpleNamespace(issues=[], unclassified=0, owners=[]),
    )

    result = validate_tool(
        mod_settings(fake_mod_root),
        cast(Any, Runner()),
        files=["events/test_events.txt"],
        delta=True,
        baseline="main",
        counts_only=True,
    )

    assert result["unattributed"] == 17
    assert result["validators"][0]["unattributed"] == 17
    assert result["counts"] == {"error": 0, "warning": 0, "info": 0}
    assert result["unclassified"] == 0
    assert "issues" not in result


def test_validate_all_top_level_failure_when_any_validator_fails(fake_mod_root):
    # Regression: the run-all summary used to hardcode ok=True, burying a
    # broken validator in the per-validator list.
    plant_validator(fake_mod_root, "good", _GOOD)
    plant_validator(fake_mod_root, "broken", _BROKEN)
    result = validate_tool(mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root))
    assert result["ok"] is False
    good = next(v for v in result["validators"] if v["name"] == "good")
    broken = next(v for v in result["validators"] if v["name"] == "broken")
    assert good["ok"] is True
    assert broken["ok"] is False
    assert "SyntaxError" in broken["error"]
    # Failed runs contribute no issues or counts to the summary.
    assert result["counts"] == {"error": 1, "warning": 1, "info": 0}


def test_validate_single_validator_propagates_failure(fake_mod_root):
    plant_validator(fake_mod_root, "broken", _BROKEN)
    result = validate_tool(
        mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root), validator="broken"
    )
    assert result["ok"] is False
    assert "SyntaxError" in result["error"]


def test_validate_single_validator_strict_folds_warnings_into_errors(fake_mod_root):
    plant_validator(fake_mod_root, "warnonly", _WARNING_ONLY)
    result = validate_tool(
        mod_settings(fake_mod_root),
        ValidatorRunner(fake_mod_root),
        validator="warnonly",
        strict=True,
    )
    assert result["ok"] is True
    assert result["counts"] == {"error": 2, "warning": 0, "info": 0}


def test_validate_single_validator_non_strict_counts_unchanged(fake_mod_root):
    plant_validator(fake_mod_root, "warnonly", _WARNING_ONLY)
    result = validate_tool(
        mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root), validator="warnonly"
    )
    assert result["ok"] is True
    assert result["counts"] == {"error": 0, "warning": 2, "info": 0}


def test_validate_single_validator_counts_only_omits_the_issues(fake_mod_root):
    plant_validator(fake_mod_root, "warnonly", _WARNING_ONLY)
    result = validate_tool(
        mod_settings(fake_mod_root),
        ValidatorRunner(fake_mod_root),
        validator="warnonly",
        counts_only=True,
    )
    assert result["ok"] is True
    assert "issues" not in result
    assert result["issues_total_after_filter"] == 2
    assert result["counts"] == {"error": 0, "warning": 2, "info": 0}


@pytest.mark.parametrize("validator", ["warnonly", None])
@pytest.mark.parametrize("oversized_line", [1, 2])
def test_validate_budget_keeps_whole_issues_and_reports_omissions(
    fake_mod_root, validator, oversized_line
):
    source = _WARNING_ONLY.replace(f'message="w{oversized_line}"', 'message="é" * 30000')
    plant_validator(fake_mod_root, "warnonly", source)
    result = validate_tool(
        mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root), validator=validator, limit=-1
    )

    assert result["ok"] is True
    assert result["truncated"] is True
    assert result["size_truncated"] is True
    assert result["issues_total_after_filter"] == result["counts"]["warning"] == 2
    assert [i["line"] for i in result["issues"]] == list(range(1, oversized_line))
    assert result["issues_dropped"] == 2 - len(result["issues"])
    assert mcp_result_size(result) <= BUDGET_BYTES


def test_validate_counts_only_keeps_totals_when_validator_details_exceed_budget(fake_mod_root):
    plant_validator(fake_mod_root, "large", _GOOD.replace('"Good"', repr("x" * 60_000)))
    result = validate_tool(
        mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root), counts_only=True
    )

    assert result["ok"] is True
    assert result["truncated"] is True
    assert result["validators_dropped"] == 1
    assert result["issues_total_after_filter"] == 2
    assert result["counts"] == {"error": 1, "warning": 1, "info": 0}
    assert "issues" not in result and "issues_dropped" not in result
    assert mcp_result_size(result) <= BUDGET_BYTES


def test_validate_list_reports_a_limit_it_cannot_read(fake_mod_root):
    assert validate_list_tool(mod_settings(fake_mod_root), limit="many") == {
        "ok": False,
        "error": "limit must be an integer, got 'many'",
    }


def test_validate_all_strict_still_folds_aggregate_counts(fake_mod_root):
    plant_validator(fake_mod_root, "warnonly", _WARNING_ONLY)
    result = validate_tool(mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root), strict=True)
    assert result["ok"] is True
    assert result["counts"] == {"error": 2, "warning": 0, "info": 0}


def test_validate_all_strict_folds_each_validator_breakdown(fake_mod_root):
    """The per-validator counts must sum to the strict total (#54).

    They were captured before the fold, so `overall` was strict while the
    breakdown stayed raw and a caller reconciling the two saw a warning count
    that appeared in one place and not the other.
    """
    plant_validator(fake_mod_root, "warnonly", _WARNING_ONLY)
    plant_validator(fake_mod_root, "good", _GOOD)

    result = validate_tool(mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root), strict=True)

    assert result["counts"] == {"error": 4, "warning": 0, "info": 0}

    by_name = {v["name"]: v["counts"] for v in result["validators"]}
    assert by_name["warnonly"] == {"error": 2, "warning": 0, "info": 0}
    assert by_name["good"] == {"error": 2, "warning": 0, "info": 0}

    # The property the issue names, asserted directly rather than implied by
    # the two equalities above.
    for key in ("error", "warning", "info"):
        assert sum(c.get(key, 0) for c in by_name.values()) == result["counts"][key]


def test_validate_all_non_strict_breakdown_is_unchanged(fake_mod_root):
    """Control. A fold applied unconditionally would pass the test above."""
    plant_validator(fake_mod_root, "warnonly", _WARNING_ONLY)
    plant_validator(fake_mod_root, "good", _GOOD)

    result = validate_tool(mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root))

    assert result["counts"] == {"error": 1, "warning": 3, "info": 0}
    by_name = {v["name"]: v["counts"] for v in result["validators"]}
    assert by_name["warnonly"] == {"error": 0, "warning": 2, "info": 0}
    assert by_name["good"] == {"error": 1, "warning": 1, "info": 0}


def test_validate_all_strict_leaves_a_failed_validator_without_counts(fake_mod_root):
    """A validator that could not run reported no counts, and strict must not
    invent an {"error": 0, "warning": 0} for it."""
    plant_validator(fake_mod_root, "warnonly", _WARNING_ONLY)
    plant_validator(fake_mod_root, "broken", _BROKEN)

    result = validate_tool(mod_settings(fake_mod_root), ValidatorRunner(fake_mod_root), strict=True)

    broken = next(v for v in result["validators"] if v["name"] == "broken")
    assert broken["ok"] is False
    assert broken["counts"] == {}


def _fake_report_lib():
    class Issue:
        def __init__(self, **values):
            self.severity = values.get("severity", "error")
            self.category = values.get("category", "")
            self.message = values.get("message", "")
            self.file = values.get("file", "")
            self.line = values.get("line", 0)
            self.validator = values.get("validator", "")
            self.detected_by = values.get("detected_by", [])

        @classmethod
        def from_dict(cls, values, validator=""):
            return cls(
                severity=values.get("severity", "error"),
                category=values.get("category", ""),
                message=values.get("message", ""),
                file=values.get("file", ""),
                line=int(values.get("line", 0) or 0),
                validator=values.get("validator", validator),
                detected_by=list(values.get("detected_by", [])),
            )

        def to_dict(self):
            return {
                "severity": self.severity,
                "category": self.category,
                "message": self.message,
                "file": self.file,
                "line": self.line,
                "validator": self.validator,
                "detected_by": self.detected_by,
            }

    class Baseline:
        def __init__(self, meta, keys):
            self.meta = meta
            self.keys = keys

    def issue_key(issue):
        if not issue.category or not issue.file or issue.line <= 0 or not issue.message:
            return None
        return (issue.severity, issue.category, issue.file, issue.line, issue.message)

    def dedupe(issues):
        merged: dict[tuple, Any] = {}
        for issue in issues:
            key = (issue.category, issue.file, issue.line, issue.message)
            kept = merged.setdefault(key, issue)
            if kept is issue:
                continue
            if issue.validator not in (kept.validator, *kept.detected_by):
                kept.detected_by.append(issue.validator)
            if issue.severity == "error" and kept.severity == "warning":
                kept.severity = "error"
        return list(merged.values())

    def classify(issues, baseline):
        new_issues = []
        for issue in issues:
            if issue_key(issue) is not None and issue_key(issue) not in baseline.keys:
                new_issues.append(issue)
        return SimpleNamespace(new_issues=new_issues)

    def load_issues(directory):
        issues: list[Issue] = []
        for path in Path(directory).glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list):
                issues.extend(Issue.from_dict(item, validator=path.stem) for item in data)
        return dedupe(issues)

    return SimpleNamespace(
        Issue=Issue,
        Baseline=Baseline,
        issue_key=issue_key,
        dedupe=dedupe,
        classify=classify,
        load_issues=load_issues,
    )


def _delta_settings(mod_root):
    (mod_root / "events").mkdir(exist_ok=True)
    (mod_root / "events" / "a.txt").write_text("synthetic", encoding="utf-8")
    return mod_settings(mod_root)


def _delta_helper():
    return importlib.import_module("md_mcp.analysis.issue_delta").new_issue_dicts


def _patch_fake_report_lib(monkeypatch):
    fake_report = _fake_report_lib()
    helper_globals = _delta_helper().__globals__
    monkeypatch.setitem(helper_globals, "_report_lib", lambda _: fake_report)
    return fake_report


def _patch_fake_baseline(monkeypatch, baseline_issues):
    _patch_fake_report_lib(monkeypatch)
    helper_globals = _delta_helper().__globals__
    monkeypatch.setitem(
        helper_globals,
        "_load_baseline_issues",
        lambda _settings, _baseline, _lib: (list(baseline_issues), {}),
    )


class _FakeRunner:
    def __init__(self, issues):
        self.issues = issues
        self.calls = []

    def run(self, validator, **kwargs):
        self.calls.append(validator)
        counts = {"error": 0, "warning": 0, "info": 0}
        for issue in self.issues:
            severity = issue.get("severity", "info")
            counts[severity] += 1
        return {"ok": True, "validator": validator, "counts": counts, "issues": self.issues}


def test_validate_delta_returns_only_synthetic_new_issue(fake_mod_root, monkeypatch):
    settings = _delta_settings(fake_mod_root)
    fake_report = _fake_report_lib()
    baseline = [
        fake_report.Issue.from_dict(
            {
                "severity": "warning",
                "category": "synthetic",
                "message": "existing",
                "file": "events/a.txt",
                "line": 3,
            }
        )
    ]
    _patch_fake_baseline(monkeypatch, baseline)
    runner = _FakeRunner(
        [
            {
                "severity": "warning",
                "category": "synthetic",
                "message": "existing",
                "file": "a.txt",
                "line": 3,
            },
            {
                "severity": "error",
                "category": "synthetic",
                "message": "new finding",
                "file": "a.txt",
                "line": 4,
            },
        ]
    )

    result = _validate_tool_with_delta(
        settings, runner, validator="synthetic", delta=True, baseline="fake"
    )

    assert result["ok"] is True
    assert result["counts"] == {"error": 1, "warning": 0, "info": 0}
    assert result["issues_total_after_filter"] == 1
    assert result["issues"][0]["message"] == "new finding"
    assert result["issues"][0]["file"] == "events/a.txt"


def test_validate_delta_caps_only_new_issues(fake_mod_root, monkeypatch):
    settings = _delta_settings(fake_mod_root)
    _patch_fake_baseline(monkeypatch, [])
    runner = _FakeRunner(
        [
            {
                "severity": "error",
                "category": "synthetic",
                "message": "first",
                "file": "events/a.txt",
                "line": 3,
            },
            {
                "severity": "warning",
                "category": "synthetic",
                "message": "second",
                "file": "events/a.txt",
                "line": 4,
            },
        ]
    )

    result = _validate_tool_with_delta(
        settings, runner, validator="synthetic", delta=True, baseline="fake", limit=1
    )

    assert result["counts"] == {"error": 1, "warning": 1, "info": 0}
    assert result["issues_total_after_filter"] == 2
    assert result["truncated"] is True
    assert len(result["issues"]) == 1


def test_validate_delta_does_not_invent_counts_for_failed_validator(fake_mod_root, monkeypatch):
    plant_validator(fake_mod_root, "good", _GOOD)
    plant_validator(fake_mod_root, "broken", _BROKEN)
    _patch_fake_baseline(monkeypatch, [])

    class Runner:
        def run(self, validator, **kwargs):
            if validator == "broken":
                return {"ok": False, "error": "failed"}
            return {"ok": True, "counts": {"error": 0, "warning": 0, "info": 0}, "issues": []}

    result = _validate_tool_with_delta(
        mod_settings(fake_mod_root), Runner(), delta=True, strict=True
    )

    broken = next(entry for entry in result["validators"] if entry["name"] == "broken")
    assert result["ok"] is False
    assert broken["counts"] == {}


def test_validate_delta_requires_explicit_baseline(fake_mod_root, monkeypatch):
    settings = _delta_settings(fake_mod_root)
    _patch_fake_report_lib(monkeypatch)

    runner = _FakeRunner([])
    result = _validate_tool_with_delta(settings, runner, validator="synthetic", delta=True)

    assert result["ok"] is False
    assert "Delta mode requires an explicit `baseline`" in result["error"]
    assert runner.calls == []


def test_validate_delta_leaves_unkeyable_issue_unclassified(fake_mod_root, monkeypatch):
    settings = _delta_settings(fake_mod_root)
    _patch_fake_baseline(monkeypatch, [])
    issue = {
        "severity": "warning",
        "category": "synthetic",
        "message": "unlocated finding",
        "file": "",
    }

    result = _validate_tool_with_delta(
        settings, _FakeRunner([issue]), validator="synthetic", delta=True, baseline="fake"
    )

    assert result["ok"] is True
    assert result["issues"] == []
    assert result["counts"] == {"error": 0, "warning": 0, "info": 0}
    assert result["unclassified"] == 1


def test_validate_delta_duplicate_basename_is_unclassified_not_new(fake_mod_root, monkeypatch):
    settings = _delta_settings(fake_mod_root)
    (fake_mod_root / "common").mkdir(exist_ok=True)
    (fake_mod_root / "common" / "a.txt").write_text("synthetic", encoding="utf-8")
    _patch_fake_baseline(monkeypatch, [])
    issue = {
        "severity": "error",
        "category": "synthetic",
        "message": "ambiguous",
        "file": "a.txt",
        "line": 2,
    }

    result = _validate_tool_with_delta(
        settings, _FakeRunner([issue]), validator="synthetic", delta=True, baseline="fake"
    )

    assert result["issues"] == []
    assert result["unclassified"] == 1


def _run_all_delta(fake_mod_root, monkeypatch, by_validator, **kwargs):
    for name in by_validator:
        plant_validator(fake_mod_root, name, _GOOD)
    settings = _delta_settings(fake_mod_root)
    _patch_fake_baseline(monkeypatch, [])

    class Runner:
        def run(self, validator, **_kwargs):
            issues = by_validator[validator]
            counts = {"error": 0, "warning": 0, "info": 0}
            for issue in issues:
                counts[issue["severity"]] += 1
            return {"ok": True, "counts": counts, "issues": issues}

    return _validate_tool_with_delta(settings, Runner(), delta=True, baseline="fake", **kwargs)


def _shared(severity):
    return {
        "severity": severity,
        "category": "synthetic",
        "message": "shared",
        "file": "events/a.txt",
        "line": 5,
    }


def test_validate_delta_breakdown_sums_to_deduped_total_for_duplicates(fake_mod_root, monkeypatch):
    result = _run_all_delta(
        fake_mod_root, monkeypatch, {"alpha": [_shared("warning")], "beta": [_shared("warning")]}
    )

    per = {entry["name"]: entry["counts"] for entry in result["validators"]}
    assert result["counts"] == {"error": 0, "warning": 1, "info": 0}
    assert per["alpha"] == {"error": 0, "warning": 1, "info": 0}
    assert per["beta"] == {"error": 0, "warning": 0, "info": 0}


def test_validate_delta_breakdown_credits_escalated_severity_to_reporter(
    fake_mod_root, monkeypatch
):
    result = _run_all_delta(
        fake_mod_root, monkeypatch, {"alpha": [_shared("warning")], "beta": [_shared("error")]}
    )

    per = {entry["name"]: entry["counts"] for entry in result["validators"]}
    assert result["counts"] == {"error": 1, "warning": 0, "info": 0}
    assert per["alpha"] == {"error": 0, "warning": 0, "info": 0}
    assert per["beta"] == {"error": 1, "warning": 0, "info": 0}
    assert result["issues"][0]["detected_by"] == ["beta"]


def test_validate_delta_counts_all_owners_before_filtering_and_capping(fake_mod_root, monkeypatch):
    result = _run_all_delta(
        fake_mod_root,
        monkeypatch,
        {
            "alpha": [_shared("warning"), {**_shared("info"), "line": 6}],
            "beta": [_shared("error"), {**_shared("warning"), "line": 7}],
        },
        strict=True,
        severity_min="warning",
        limit=1,
    )

    per = {entry["name"]: entry["counts"] for entry in result["validators"]}
    assert per["alpha"] == {"error": 0, "warning": 0, "info": 1}
    assert per["beta"] == {"error": 2, "warning": 0, "info": 0}
    assert result["counts"] == {"error": 2, "warning": 0, "info": 1}
    assert result["issues_total_after_filter"] == 2
    assert result["truncated"] and len(result["issues"]) == 1


def test_validate_delta_bare_main_is_a_ref_not_a_cwd_file(fake_mod_root, monkeypatch, tmp_path):
    settings = _delta_settings(fake_mod_root)
    _patch_fake_report_lib(monkeypatch)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "main").write_text("not a snapshot", encoding="utf-8")

    result = _validate_tool_with_delta(
        settings, _FakeRunner([]), validator="synthetic", delta=True, baseline="main"
    )

    expected_path = settings.cache_dir / "validator-baselines" / "main.json"
    assert result["ok"] is False
    assert str(expected_path) in result["error"]
    assert "Could not read baseline snapshot" not in result["error"]


def test_validate_delta_clean_run_returns_empty_issues(fake_mod_root, monkeypatch):
    settings = _delta_settings(fake_mod_root)
    fake_report = _fake_report_lib()
    issue = {
        "severity": "error",
        "category": "synthetic",
        "message": "already known",
        "file": "events/a.txt",
        "line": 3,
    }
    _patch_fake_baseline(monkeypatch, [fake_report.Issue.from_dict(issue)])

    result = _validate_tool_with_delta(
        settings, _FakeRunner([issue]), validator="synthetic", delta=True, baseline="fake"
    )

    assert result["ok"] is True
    assert result["counts"] == {"error": 0, "warning": 0, "info": 0}
    assert result["issues_total_after_filter"] == 0
    assert result["issues"] == []
    assert result["truncated"] is False


_REAL_REPORT_LIB = Path("/mnt/Linux/github-projects/Millennium-Dawn/tools/report_lib")


@pytest.mark.skipif(
    not _REAL_REPORT_LIB.is_dir(), reason="sibling Millennium Dawn checkout unavailable"
)
@pytest.mark.parametrize("line", [0, 3])
def test_validate_delta_uses_real_sibling_report_lib(tmp_path, line):
    mod_root = _REAL_REPORT_LIB.parent.parent
    settings = Settings(mod_root=mod_root, vanilla_path=None, cache_dir=tmp_path / "cache")
    baseline_file = tmp_path / "baseline.json"
    baseline_file.write_text(
        json.dumps(
            [
                {
                    "severity": "error",
                    "category": "synthetic",
                    "message": "known",
                    "file": "events/synthetic.txt",
                    "line": line,
                }
            ]
        ),
        encoding="utf-8",
    )
    records = [
        (
            {
                "severity": "error",
                "category": "synthetic",
                "message": "known",
                "file": "events/synthetic.txt",
                "line": line,
            },
            "synthetic",
        ),
        (
            {
                "severity": "warning",
                "category": "synthetic",
                "message": "new",
                "file": "events/synthetic.txt",
                "line": 4,
            },
            "synthetic",
        ),
    ]

    delta_helper = _delta_helper()
    new_issues = delta_helper(settings, records, str(baseline_file)).issues
    baseline_dir = tmp_path / "baseline-sidecars"
    baseline_dir.mkdir()
    (baseline_dir / "synthetic.json").write_text(
        baseline_file.read_text(encoding="utf-8"), encoding="utf-8"
    )
    toolshash = importlib.import_module("md_mcp.analysis.issue_delta")._compute_toolshash(mod_root)
    (baseline_dir / "baseline-meta.json").write_text(
        json.dumps({"toolshash": toolshash, "sidecars": ["synthetic.json"]}),
        encoding="utf-8",
    )
    sidecar_new_issues = delta_helper(settings, records, str(baseline_dir)).issues

    assert new_issues == [
        {
            "severity": "warning",
            "category": "synthetic",
            "message": "new",
            "file": "events/synthetic.txt",
            "line": 4,
            "validator": "synthetic",
            "detected_by": [],
        }
    ]
    assert sidecar_new_issues == new_issues


@pytest.mark.parametrize(
    ("mode", "arguments", "parallel"),
    [
        ("isolated", {}, True),
        ("isolated", {"files": []}, False),
        ("isolated", {"files": ["events/a.txt"]}, False),
        ("isolated", {"staged_only": True}, False),
        ("isolated", {"delta": True, "baseline": "baseline"}, False),
        ("in_process", {}, False),
        ("isolated", {"validator": "ordinary"}, False),
    ],
)
def test_validate_dispatches_only_default_isolated_run_all_to_run_many(
    fake_mod_root, monkeypatch, mode, arguments, parallel
):
    plant_validator(fake_mod_root, "ordinary", _GOOD)
    (fake_mod_root / "events").mkdir(exist_ok=True)
    (fake_mod_root / "events" / "a.txt").write_text("x", encoding="utf-8")
    if arguments.get("delta"):
        monkeypatch.setattr(validation_tools, "prepare_baseline", lambda *_args: object())
        monkeypatch.setattr(
            validation_tools,
            "new_issue_dicts",
            lambda *_args, **_kwargs: SimpleNamespace(issues=[], unclassified=0, owners=[]),
        )

    class Runner:
        def __init__(self):
            self.mode = mode
            self.calls = []

        def run_many(self, names, *, args):
            self.calls.append(("many", names, args))
            return [self.result(name) for name in names]

        def run(self, name, *, _worker_budget=None, **kwargs):
            assert _worker_budget is None
            self.calls.append(("one", name, kwargs))
            return self.result(name)

        @staticmethod
        def result(name):
            return {
                "ok": True,
                "validator": name,
                "issues": [],
                "counts": {"error": 0, "warning": 0, "info": 0},
            }

    runner = cast(Any, Runner())
    validate_tool(mod_settings(fake_mod_root), runner, **arguments)

    if parallel:
        assert runner.calls == [("many", ["ordinary"], {})]
    elif arguments.get("validator"):
        assert runner.calls == [("one", "ordinary", {"staged_only": False, "files": None})]
    else:
        assert runner.calls == [
            (
                "one",
                "ordinary",
                {
                    "staged_only": arguments.get("staged_only", False),
                    "files": arguments.get("files"),
                },
            )
        ]


def test_validate_run_all_excludes_manual_and_commit_only_but_named_calls_remain(fake_mod_root):
    for name in ("standardization", "mesh_textures", "ordinary"):
        plant_validator(fake_mod_root, name, _GOOD)
    calls = []

    class Runner:
        mode = "in_process"

        def run(self, name, **kwargs):
            calls.append(name)
            return {
                "ok": True,
                "issues": [],
                "counts": {"error": 0, "warning": 0, "info": 0},
            }

    runner = cast(Any, Runner())
    all_result = validate_tool(mod_settings(fake_mod_root), runner)
    assert calls == ["ordinary"]
    assert all_result["skipped_implicit"] == ["mesh_textures", "standardization"]

    calls.clear()
    named = validate_tool(mod_settings(fake_mod_root), runner, validator="standardization")
    assert named["ok"] is True
    assert calls == ["standardization"]


@pytest.mark.parametrize("unresolvable", [".", "events/test_events.txt"])
def test_unresolvable_overlay_scope_does_not_fall_back_to_base(
    fake_mod_root, tmp_path, monkeypatch, unresolvable
):
    overlay = tmp_path / "overlay"
    overlay.mkdir()
    settings = Settings(
        mod_root=fake_mod_root,
        vanilla_path=None,
        cache_dir=tmp_path / "cache",
        submod_root=overlay,
    )
    path = "events/test_events.txt"
    original_resolve = Path.resolve

    def fail_overlay(candidate, *args, **kwargs):
        if candidate == overlay / unresolvable:
            raise OSError("cannot resolve overlay path")
        return original_resolve(candidate, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", fail_overlay)
    result = validate_tool(settings, ValidatorRunner(fake_mod_root), files=[path])
    assert result == {"ok": False, "error": f"scope file not found: {path}", "missing": [path]}
