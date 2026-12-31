"""Linting & branch-review tools.

The MCP surface exposes a single **`lint`** tool that runs the whole linting
suite. The functions in this module are the per-check wrappers around scripts
in `Millennium-Dawn/tools/`:

  * `tools/linting/check_common_mistakes.py`        — `file:line: message`
  * `tools/linting/validate_mod_encoding.py`        — per-file `Valid` / `Invalid UTF-8 encoding`
  * `tools/linting/validate_localization_encoding.py` — per-file `Missing UTF-8 BOM`
  * `tools/analysis/review_branch.py`               — freeform diff summary

Brace, style, and coding-standards checks were absorbed into
`tools/validation/validate_style.py` on the mod side. The dispatcher runs that
validator by default for full-tree and applicable script scopes rather than
wrapping it as a lint script.

Pattern: subprocess the script, regex-parse its line output, emit structured
issues. Each wrapper returns `{name, ok, issues, exit_code, stderr_tail, counts}`.
The orchestrator (`lint_tool`) aggregates these, applies severity + cap filters,
and wraps the result in `enforce_budget`.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Iterator, Optional, Sequence

from ..analysis.suppressions import SUPPRESSION_SOURCE, suppressed_count
from ..util.git import GitError, run_git
from ..util.pathing import contained, roots_for
from ..util.process import run_in_group
from ..util.response import MAX_TEXT_BYTES, clip_utf8, coerce_int, enforce_budget, fit_prefix
from ..validators import (
    IMPLICIT_RUN_ALL_EXCLUDED,
    SEVERITY_RANK,
    SLOW_VALIDATORS,
    ValidatorRunner,
    count_severities,
)
from ..validators.attribution import normalize_path
from .lint_fixers import _load_changelog_core
from .lint_validators import (
    EQUIPMENT_VARIANT_PREFIXES,
    STYLE_PREFIXES,
    run_validators_for_lint,
    select_validators,
)
from .upstream_analysis import tick_spot_check_tool
from .validation_tools import _classify_scope_files, filter_and_cap

_LINT_LINE_RE = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+):\s*(?P<msg>.+)$")

# validate_mod_encoding emits one line per file on stdout/stderr.
_MOD_ENC_OK_RE = re.compile(r"^(?P<file>.+?):\s+Valid UTF-8 encoding\s*$")
_MOD_ENC_BAD_RE = re.compile(r"^(?P<file>.+?):\s+Invalid UTF-8 encoding\s+-\s+(?P<msg>.+)$")

# validate_localization_encoding emits the BOM-missing diagnostic.
_LOC_ENC_BAD_RE = re.compile(r"^(?P<file>.+?):\s+Missing UTF-8 BOM.*$")

# ANSI escape stripper for scripts that emit colour codes.
_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

# Characters of file names one command line holds. Windows allows 32,767 in all.
_ARGS_LIMIT = 30_000 if os.name == "nt" else 500_000


def _review_payload(
    base: str,
    *,
    proc: Optional[subprocess.CompletedProcess] = None,
    error: Optional[str] = None,
    offset: Optional[int] = None,
) -> dict:
    """Shape and guard a review report on both subprocess paths."""
    if proc is not None and proc.returncode != 0:
        error = (
            proc.stderr or ""
        ).strip() or f"review_branch.py exited with status {proc.returncode}"
    if proc is None or proc.returncode != 0:
        result = {
            "ok": False,
            "base": base,
            # The tail: a traceback names its exception on the last line.
            "error": str(error or "")[-2_000:],
            "report": "",
            "report_bytes": 0,
            "report_returned_bytes": 0,
            "report_truncated": False,
            "exit_code": None if proc is None else proc.returncode,
            "stderr": "",
        }
        return enforce_budget(result, heavy_keys=("report", "stderr", "error"))
    raw_report = proc.stdout or ""
    start = max(0, offset or 0)
    chunk, chunk_bytes, _, _ = clip_utf8(raw_report[start:], MAX_TEXT_BYTES)
    report_bytes = chunk_bytes + len(raw_report[:start].encode("utf-8"))

    def page(chars: int) -> dict:
        report = chunk[:chars]
        end = start + chars
        more = end < len(raw_report)
        result = {
            "ok": True,
            "base": base,
            "report": report,
            "report_bytes": report_bytes,
            "report_returned_bytes": len(report.encode("utf-8")),
            "report_truncated": start > 0 or more,
            "exit_code": proc.returncode,
            "stderr": proc.stderr[-2000:] if proc.stderr else "",
        }
        if offset is not None:
            result["report_total_chars"] = len(raw_report)
            result["report_offset"] = start
            result["report_next_offset"] = end if more else None
        return result

    # A diff full of tabs grows when JSON-escaped; shorten the page rather than drop it.
    size = len(chunk)
    return enforce_budget(
        fit_prefix(page(size), size, page), heavy_keys=("report", "stderr", "error")
    )


def _failure_payload(proc: subprocess.CompletedProcess, error: str) -> dict:
    stderr_tail = (proc.stderr or "")[-1000:]
    output_tail = stderr_tail or (proc.stdout or "")[-1000:]
    if output_tail.strip():
        error = f"{error}. Output tail: {output_tail.strip()}"
    return {
        "ok": False,
        "error": error,
        "exit_code": proc.returncode,
        "stderr_tail": stderr_tail,
    }


def _completed_process_failure(
    script: Path,
    proc: subprocess.CompletedProcess,
    issue_count: int,
) -> Optional[dict]:
    # A Python traceback on stderr means the script died mid-scan: whatever
    # issues were parsed came from a partial run, and exit 1 no longer means
    # "issues found". Report the crash instead of the partial output.
    if "Traceback (most recent call last):" in (proc.stderr or ""):
        return _failure_payload(proc, f"{script.name} crashed mid-run (traceback on stderr)")

    if proc.returncode == 0 or (proc.returncode == 1 and issue_count):
        return None

    if proc.returncode == 1:
        error = f"{script.name} exited with code 1 without recognized diagnostics"
    else:
        error = f"{script.name} exited with unexpected code {proc.returncode}"
    return _failure_payload(proc, error)


def lint_common_mistakes_tool(
    mod_root: Path,
    *,
    mode: str = "staged",
    files: Optional[list[str]] = None,
    submod_root: Optional[Path] = None,
) -> dict:
    """Run `tools/linting/check_common_mistakes.py` and return structured issues.

    Args:
        mode  — `staged` (only git-staged files; fast) or `all` (full scan)
        files — explicit file list (mod-relative); overrides `mode`
    """
    script = mod_root / "tools" / "linting" / "check_common_mistakes.py"

    def collect(line: str) -> Optional[dict]:
        m = _LINT_LINE_RE.match(line)
        if not m:
            return None
        # The script also prints summary lines like `Checked N files` — skip if file
        # doesn't look like a path (no slash).
        file_path = m.group("file")
        if "/" not in file_path and "\\" not in file_path:
            return None
        return {
            "file": file_path,
            "line": int(m.group("line")),
            "message": m.group("msg"),
            "severity": "warning",
        }

    return _run_parsed_script(
        script,
        mod_root,
        list(files) if files else ["--mode", mode],
        collect,
        timeout=300,
        combined=False,
        limit=None,
        extra=lambda stderr, issues: {
            "count": len(issues),
            "mode": "files" if files else mode,
            "stderr": stderr[-2000:],
        },
        cwd=submod_root,
    )


def lint_changelog_tool(
    mod_root: Path,
    *,
    submod_root: Optional[Path] = None,
) -> dict:
    """Check changelog ordering; absent files skip, checker and read errors fail."""
    roots = roots_for(mod_root, None, submod_root)
    changelog = next(
        (root / "Changelog.txt" for root in roots if (root / "Changelog.txt").is_file()), None
    )
    if changelog is None:
        return {
            "ok": True,
            "total": 0,
            "issues": [],
            "exit_code": 0,
            "skipped": "Changelog.txt not found",
        }
    try:
        module = _load_changelog_core(mod_root)
        text = changelog.read_bytes().decode("utf-8-sig")
        errors = module.check_lines(text.splitlines())
    except (ImportError, OSError, UnicodeDecodeError) as exc:
        return {"ok": False, "total": 0, "issues": [], "error": str(exc)}
    issues = []
    for message in errors:
        match = re.match(r"line (\d+): (.*)", message)
        if match:
            issues.append(
                {
                    "file": "Changelog.txt",
                    "line": int(match.group(1)),
                    "message": match.group(2),
                    "severity": "warning",
                }
            )
    return {"ok": True, "total": len(issues), "issues": issues, "exit_code": 0}


def review_branch_tool(
    mod_root: Path,
    base: str = "main",
    *,
    offset: int | float | str | None = None,
    submod_root: Optional[Path] = None,
) -> dict:
    """Run `tools/analysis/review_branch.py` and return a bounded text summary.

    The script produces a human-readable digest (commits, file diffs, content
    summary). The report is clipped by UTF-8 bytes; `offset` pages it by
    characters. A nonzero exit, such as an unknown base, is `ok: false`.
    """
    try:
        start = None if offset is None else coerce_int(offset, name="offset", default=0)
    except ValueError as exc:
        return _review_payload(base, error=str(exc))
    script = mod_root / "tools" / "analysis" / "review_branch.py"
    proc, err = _run_script(script, mod_root, [base], cwd=submod_root)
    if proc is None:
        return _review_payload(base, error=err)
    return _review_payload(base, proc=proc, offset=start)


def _run_script(
    script: Path,
    mod_root: Path,
    args: list[str],
    *,
    timeout: int = 120,
    cwd: Optional[Path] = None,
) -> "tuple[Optional[subprocess.CompletedProcess], Optional[str]]":
    """Subprocess a tools/ script. Returns (proc, error_msg). One of them is None."""
    if not script.exists():
        return None, f"{script.name} not found at {script}"
    try:
        proc = run_in_group(
            [sys.executable, str(script), *args],
            cwd=str(cwd or mod_root),
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return None, f"{script.name} timed out after {timeout}s"
    except (OSError, ValueError) as e:
        return None, f"Subprocess failed: {e}"
    return proc, None


def _batches(args: list[str]) -> Iterator[list[str]]:
    """Split the arguments so that each part fits on one command line."""
    batch: list[str] = []
    size = 0
    for arg in args:
        length = len(subprocess.list2cmdline([arg])) + 1
        if batch and size + length > _ARGS_LIMIT:
            yield batch
            batch, size = [], 0
        batch.append(arg)
        size += length
    yield batch


def _run_parsed_script(
    script: Path,
    mod_root: Path,
    args: list[str],
    collect: Callable[[str], Optional[dict]],
    *,
    timeout: int = 120,
    combined: bool = True,
    limit: Optional[int] = 200,
    extra: Optional[Callable[[str, list[dict]], dict]] = None,
    cwd: Optional[Path] = None,
) -> dict:
    """Run a script, parse its output, and shape its issue response.

    A file list too long for one command line runs in several parts.
    """
    issues: list[dict] = []
    stderr = ""
    exit_code = 0
    for batch in _batches(args):
        proc, err = _run_script(script, mod_root, batch, timeout=timeout, cwd=cwd)
        if proc is None:
            return {"ok": False, "error": err}

        output = proc.stdout or ""
        if combined:
            output += "\n" + (proc.stderr or "")
        before = len(issues)
        for raw in output.splitlines():
            line = _ANSI_RE.sub("", raw).rstrip() if combined else raw.strip()
            if not line.strip():
                continue
            issue = collect(line)
            if issue is not None:
                issues.append(issue)

        failure = _completed_process_failure(script, proc, len(issues) - before)
        if failure is not None:
            return failure
        stderr += proc.stderr or ""
        exit_code = max(exit_code, proc.returncode)

    result: dict = {"ok": True, "total": len(issues)}
    if extra is not None:
        result.update(extra(stderr, issues))
    result.update({"exit_code": exit_code})
    if limit is None:
        result["issues"] = issues
        return result

    result.update(
        {
            "returned": min(limit, len(issues)),
            "truncated": len(issues) > limit,
            "issues": issues[:limit],
        }
    )
    return enforce_budget(result, page_keys=("issues",))


def _discover_mod_files(mod_root: Path, submod_root: Optional[Path]) -> list[str]:
    """List `.mod` arguments overlay first; base-only ones are absolute (cwd is the overlay)."""
    if submod_root is None:
        return sorted(p.name for p in mod_root.glob("*.mod") if p.is_file())
    overlay = sorted(p.name for p in submod_root.glob("*.mod") if p.is_file())
    base = [str(p) for p in sorted(mod_root.glob("*.mod")) if p.is_file() and p.name not in overlay]
    return overlay + base


def lint_mod_encoding_tool(
    mod_root: Path,
    *,
    files: Optional[list[str]] = None,
    limit: int = 200,
    submod_root: Optional[Path] = None,
) -> dict:
    """Run `tools/linting/validate_mod_encoding.py` against `.mod` files.

    With no `files`, defaults to every `.mod` file under the mod root, with
    overlay descriptors shadowing base ones of the same name.
    """
    script = mod_root / "tools" / "linting" / "validate_mod_encoding.py"
    if files is None:
        files = _discover_mod_files(mod_root, submod_root)
    if not files:
        return {
            "ok": True,
            "total": 0,
            "issues": [],
            "exit_code": 0,
            "skipped": "no .mod files found",
        }

    checked = 0

    def collect(line: str) -> Optional[dict]:
        nonlocal checked
        m = _MOD_ENC_OK_RE.match(line)
        if m:
            checked += 1
            return None
        m = _MOD_ENC_BAD_RE.match(line)
        if not m:
            return None
        return {
            "file": m.group("file").strip(),
            "message": f"Invalid UTF-8 encoding: {m.group('msg').strip()}",
            "severity": "error",
        }

    return _run_parsed_script(
        script,
        mod_root,
        list(files),
        collect,
        limit=limit,
        extra=lambda stderr, issues: {"checked": checked + len(issues)},
        cwd=submod_root,
    )


def lint_loc_encoding_tool(
    mod_root: Path,
    *,
    files: Optional[list[str]] = None,
    limit: int = 200,
    submod_root: Optional[Path] = None,
) -> dict:
    """Run `tools/linting/validate_localization_encoding.py` (English loc YAML BOM check).

    With no `files`, the script auto-discovers every English loc YAML.
    `--fix` is **never** passed — this tool is read-only by design; use
    Edit/Write to add BOMs.
    """
    script = mod_root / "tools" / "linting" / "validate_localization_encoding.py"
    args: list[str] = list(files) if files else []

    def collect(line: str) -> Optional[dict]:
        m = _LOC_ENC_BAD_RE.match(line)
        if not m:
            return None
        return {
            "file": m.group("file").strip(),
            "message": "Missing UTF-8 BOM (required for HOI4 localization)",
            "severity": "error",
        }

    return _run_parsed_script(script, mod_root, args, collect, limit=limit, cwd=submod_root)


# ---------------------------------------------------------------------------
# Unified lint dispatcher
# ---------------------------------------------------------------------------

_VALID_MODES: tuple[str, ...] = ("changed", "staged", "all")

_ALL_CHECKS: tuple[str, ...] = (
    "common_mistakes",
    "mod_encoding",
    "loc_encoding",
    "changelog",
)

# Expensive analysis remains opt-in and accepts only explicit file scopes.
_EXPLICIT_CHECKS: tuple[str, ...] = ("tick_spot_check",)


def _lint_spot_check(mod_root: Path, submod_root: Optional[Path], paths: list[str]) -> dict:
    """Run the tick spot check and shape its findings like the other lint checks."""
    result = tick_spot_check_tool(mod_root, paths, submod_root=submod_root)
    if not result.get("ok"):
        return result
    issues: list[dict] = []
    for finding in result.get("findings", []):
        severity = str(finding.get("severity", "medium")).casefold()
        lint_severity = (
            "error"
            if severity in {"critical", "high", "error"}
            else "info"
            if severity in {"low", "info"}
            else "warning"
        )
        issues.append(
            {
                "file": finding.get("file", ""),
                "line": finding.get("line"),
                "message": finding.get("message", "Tick spot-check finding"),
                "severity": lint_severity,
            }
        )
    for diagnostic in result.get("diagnostics", []):
        if diagnostic.get("suppressed"):
            continue
        fatal = bool(diagnostic.get("fatal"))
        issues.append(
            {
                "file": diagnostic.get("file", ""),
                "line": diagnostic.get("line"),
                "message": diagnostic.get("message", "Tick spot-check diagnostic"),
                "severity": "error" if fatal else "warning",
            }
        )
    return {
        "ok": True,
        "total": sum(result.get("severity_counts", {}).values()),
        "issues": issues,
        "severity_counts": result.get("severity_counts", {}),
        "diagnostics_summary": result.get("diagnostics_summary", {}),
        "exit_code": 0,
    }


def _unless_empty(files: Optional[list[str]], run: Callable[[], dict]) -> dict:
    """Run a check, or report it skipped when its scope is known to hold no files."""
    if files is not None and not files:
        return {
            "ok": True,
            "total": 0,
            "issues": [],
            "exit_code": 0,
            "skipped": "no files in scope",
        }
    return run()


def _plan_validators(
    mod_root: Path,
    submod_root: Optional[Path],
    shared_runner: Optional[ValidatorRunner],
    validators: Optional[Sequence[str]],
    *,
    style_in_scope: bool,
    relevant: Optional[list[str]],
    removed_variants: bool,
) -> tuple[Optional[ValidatorRunner], list[str], list[dict]]:
    """Expand the `validators` request into `(runner, names, setup_entries)`.

    Unknown names and a failed discovery become `ok: false` entries, so one bad
    name does not abort the whole run.
    """
    # `None` and `[]` differ intentionally: omission keeps style enforcement
    # for script scopes, while an explicit empty list disables all validators.
    if validators is None:
        validator_request = ["style"] if style_in_scope else []
    else:
        validator_request = list(validators)
    names: list[str] = []
    setup_entries: list[dict] = []
    runner: Optional[ValidatorRunner] = None
    if validator_request:
        try:
            runner = shared_runner or ValidatorRunner(mod_root, submod_root=submod_root)
            available = {v.name for v in runner.list()}
        except Exception as e:
            failed_name = "validator:style" if validators is None else "validator:setup"
            setup_entries.append(
                {
                    "name": failed_name,
                    "ok": False,
                    "error": f"Failed to discover validators: {e}",
                }
            )
            runner = None
        else:
            if validators is None:
                if "style" in available:
                    names = ["style"]
                else:
                    setup_entries.append(
                        {
                            "name": "validator:style",
                            "ok": False,
                            "error": "Default style validator is unavailable",
                        }
                    )
            else:
                expanded: set = set()
                for v in validator_request:
                    if v == "*":
                        expanded |= available - SLOW_VALIDATORS - IMPLICIT_RUN_ALL_EXCLUDED
                    elif v != "auto":
                        expanded.add(v)
                unknown_validators = sorted(expanded - available)
                for v in unknown_validators:
                    setup_entries.append(
                        {
                            "name": f"validator:{v}",
                            "ok": False,
                            "error": (
                                f"Unknown validator '{v}'. "
                                f"Valid: {sorted(available)} plus 'auto' and '*'"
                            ),
                        }
                    )
                expanded -= set(unknown_validators)
                if "auto" in validator_request:
                    expanded |= set(select_validators(relevant, available, mod_root=mod_root))
                    if removed_variants and "equipment_variants" in available:
                        expanded.add("equipment_variants")
                names = sorted(expanded)
    return runner, names, setup_entries


def _check_summary(name: str, result: dict) -> dict:
    """One check's `per_check` entry, without its issues."""
    summary = {
        "name": name,
        "ok": bool(result.get("ok")),
        "total": result.get("total", 0),
        "exit_code": result.get("exit_code"),
    }
    for key in ("diagnostics_summary", "skipped"):
        if result.get(key):
            summary[key] = result[key]
    if not result.get("ok"):
        summary["error"] = result.get("error")
        if result.get("stderr_tail"):
            summary["stderr_tail"] = result["stderr_tail"]
    return summary


def _omitted_by_severity(name: str, result: dict, issues: list[dict]) -> dict[str, int]:
    """Findings a check counted but left out of its capped `issues`."""
    if isinstance(result.get("severity_counts"), dict):
        returned = count_severities(issues)
        return {
            severity: missing
            for severity, total in result["severity_counts"].items()
            if (missing := int(total) - returned.get(severity, 0)) > 0
        }
    omitted = int(result.get("total", len(issues))) - len(issues)
    if omitted <= 0:
        return {}
    # These checks report no per-severity counts, but each has one fixed severity.
    return {"warning" if name == "common_mistakes" else "error": omitted}


def lint_tool(
    mod_root: Path,
    *,
    submod_root: Optional[Path] = None,
    mode: str = "changed",
    files: Optional[list[str]] = None,
    checks: Optional[Sequence[str]] = None,
    validators: Optional[Sequence[str]] = None,
    severity_min: str = "info",
    limit: int = 500,
    counts_only: bool = False,
    validator_runner: Optional[ValidatorRunner] = None,
) -> dict:
    """Run the linting suite. Aggregates issues from every checker into one response.

    Args:
        mode          — `changed` (default) | `staged` | `all`.
                        `changed` = staged + unstaged + untracked (everything `git status` sees).
                        `staged`  = only files in the git index.
                        `all`     = brute-scan every matching file under mod_root.
                        Ignored when `files=` is given.
        files         — explicit mod-relative or contained absolute paths. Each
                        checker filters by its own file pattern.
        checks        — subset of `_ALL_CHECKS` to run; omit for all.
        validators    — mod validators to merge into the same output. Omit to
                        run `style` for full-tree mode or scoped script files;
                        pass `[]` to disable validators. `["auto"]` selects by
                        the domain of the files in scope, `["*"]` runs every
                        fast validator, and explicit names run exactly those;
                        sentinels and names union. Slower than the lint scripts
                        because validators scan their whole domain.
        severity_min  — `info` | `warning` | `error`. Drops issues below floor.
        limit         — cap returned issues. `counts_only=True` skips the array.
        counts_only   — return only per-check counts; no `issues` array.
        validator_runner — injected shared runner; constructed lazily if omitted.
    """
    if files is None and mode not in _VALID_MODES:
        return {
            "ok": False,
            "error": f"Invalid mode '{mode}'. Use one of: {list(_VALID_MODES)}",
        }

    selected = list(checks) if checks else list(_ALL_CHECKS)
    unknown = [c for c in selected if c not in (*_ALL_CHECKS, *_EXPLICIT_CHECKS)]
    if unknown:
        return {
            "ok": False,
            "error": (
                f"Unknown check(s): {unknown}. Valid: {list((*_ALL_CHECKS, *_EXPLICIT_CHECKS))}"
            ),
        }

    # Resolve the canonical "files of interest" set.
    #   relevant=None means "no filter — let each script do its native --mode all"
    #   relevant=[]   means "user has nothing in scope — every check no-ops"
    removed_paths: list[str] = []
    missing_files: list[str] = []
    overlay_files: list[str] = []
    relevant: Optional[list[str]]
    try:
        if files is not None:
            explicit_files: list[str] = []
            for file in files:
                normalized = normalize_path(file)
                if Path(normalized).is_absolute():
                    resolved = contained(mod_root, normalized)
                    if resolved is None:
                        return {"ok": False, "error": f"{file!r} is outside the mod root"}
                    normalized = resolved.relative_to(mod_root.resolve()).as_posix()
                explicit_files.append(normalized)
            missing_files, overlay_files = _classify_scope_files(
                mod_root, submod_root, explicit_files
            )
            missing_set = set(missing_files)
            relevant = [path for path in explicit_files if path not in missing_set]
        elif mode == "all":
            relevant = None
        elif mode == "changed":
            relevant = _changed_files(mod_root, submod_root, removed=removed_paths)
        else:  # staged
            relevant = _staged_files(mod_root, submod_root)
    except GitScopeError as exc:
        return {
            "ok": False,
            "error": f"Git {exc.mode} scope discovery failed: {exc.reason}",
            "scope_error": exc.as_dict(),
        }

    relevant_set: Optional[set] = set(relevant) if relevant is not None else None
    removed_variant_paths = [
        path
        for path in removed_paths
        if path.endswith(".txt") and path.startswith(EQUIPMENT_VARIANT_PREFIXES)
    ]
    validator_relevant_set = (
        relevant_set | set(removed_variant_paths) if relevant_set is not None else None
    )
    # Explicit files were checked above. Git scopes can include staged deletions.
    present_relevant = (
        [
            path
            for path in relevant
            if (mod_root / path).is_file()
            or (submod_root is not None and (submod_root / path).is_file())
        ]
        if files is None and relevant is not None
        else relevant
    )
    # Upstream common_mistakes and style scan only these; images and .gfx just cost time.
    script_files = (
        [f for f in present_relevant if f.endswith(".txt") and f.startswith(STYLE_PREFIXES)]
        if present_relevant is not None
        else None
    )

    style_in_scope = script_files is None or bool(script_files)
    runner, validator_names, validator_setup_entries = _plan_validators(
        mod_root,
        submod_root,
        validator_runner,
        validators,
        style_in_scope=style_in_scope,
        relevant=relevant,
        removed_variants=bool(removed_variant_paths),
    )

    if present_relevant is not None:
        mod_files: Optional[list[str]] = [f for f in present_relevant if f.endswith(".mod")]
        loc_files: Optional[list[str]] = [
            f
            for f in present_relevant
            if f.startswith("localisation/english/") and f.endswith(".yml")
        ]
    else:
        # mode=all: mod_encoding + loc_encoding auto-discover when files=None.
        mod_files = None
        loc_files = None

    runners: dict[str, Callable[[], dict]] = {
        "common_mistakes": lambda: _unless_empty(
            script_files,
            lambda: lint_common_mistakes_tool(
                mod_root,
                mode="all" if script_files is None else "staged",
                files=script_files,
                submod_root=submod_root,
            ),
        ),
        "mod_encoding": lambda: _unless_empty(
            mod_files,
            lambda: lint_mod_encoding_tool(mod_root, files=mod_files, submod_root=submod_root),
        ),
        "loc_encoding": lambda: _unless_empty(
            loc_files,
            lambda: lint_loc_encoding_tool(mod_root, files=loc_files, submod_root=submod_root),
        ),
        "changelog": lambda: _unless_empty(
            ["Changelog.txt"]
            if present_relevant is None
            or any(path.casefold() == "changelog.txt" for path in present_relevant)
            else [],
            lambda: lint_changelog_tool(mod_root, submod_root=submod_root),
        ),
        "tick_spot_check": lambda: _unless_empty(
            (spot_files := [path for path in (present_relevant or []) if path.endswith(".txt")]),
            lambda: _lint_spot_check(mod_root, submod_root, spot_files),
        ),
    }

    per_check: list[dict] = []
    all_issues: list[dict] = []
    omitted_by_severity: dict[str, int] = {}
    suppressed_total = 0

    for name in selected:
        result = runners[name]()
        per_check.append(_check_summary(name, result))
        if not result.get("ok"):
            continue
        issues = result.get("issues", []) or []
        for severity, count in _omitted_by_severity(name, result, issues).items():
            omitted_by_severity[severity] = omitted_by_severity.get(severity, 0) + count
        # Tag each issue with which check produced it (helps the agent).
        for i in issues:
            i.setdefault("check", name)
        all_issues.extend(issues)

    per_check.extend(validator_setup_entries)
    validators_ran = False
    unsupported_overlay_files: list[str] = []
    unchecked_scope_files: list[str] = []
    if validator_names and runner is not None and submod_root is not None and relevant is not None:
        try:
            distinct_overlay = submod_root.resolve() != mod_root.resolve()
        except OSError, RuntimeError:
            distinct_overlay = True
        if distinct_overlay and files is None:
            # Git scopes come from the overlay worktree, including deleted paths.
            unsupported_overlay_files = sorted(
                (validator_relevant_set or set()) | set(removed_paths)
            )
        elif distinct_overlay:
            unchecked_scope_files = sorted(set(missing_files))
            unsupported_overlay_files = sorted(set(overlay_files))
    if unsupported_overlay_files or unchecked_scope_files:
        per_check.extend(
            {
                "name": f"validator:{name}",
                "ok": False,
                "error": (
                    "validator scope includes overlay or uncheckable files; "
                    "validators use the base mod only"
                ),
            }
            for name in validator_names
        )
    elif validator_names and runner is not None and not (missing_files and not relevant):
        validators_ran = True
        v_entries, v_issues = run_validators_for_lint(
            runner,
            validator_names,
            staged_only=(mode == "staged" and files is None),
            relevant_set=validator_relevant_set,
            mod_root=mod_root,
        )
        per_check.extend(v_entries)
        all_issues.extend(v_issues)
        suppressed_total += sum(suppressed_count(entry) for entry in v_entries)

    issues_capped, truncated, issues_total = filter_and_cap(
        all_issues, severity_min=severity_min, limit=limit
    )
    severity_counts = count_severities(all_issues)
    for severity, omitted in omitted_by_severity.items():
        severity_counts[severity] = severity_counts.get(severity, 0) + omitted
    severity_floor = SEVERITY_RANK.get(severity_min, 0)
    complete_total_after_filter = sum(
        count
        for severity, count in severity_counts.items()
        if SEVERITY_RANK.get(severity, 0) >= severity_floor
    )
    truncated = truncated or complete_total_after_filter > len(issues_capped)

    failed_checks = [c["name"] for c in per_check if not c.get("ok")]
    summary: dict = {
        "ok": not failed_checks,
        "mode": "files" if files is not None else mode,
        "checks_run": selected,
        "validators_run": validator_names if validators_ran else [],
        "failed_checks": failed_checks,
        "counts": severity_counts,
        "issues_total_after_filter": max(issues_total, complete_total_after_filter),
        "truncated": truncated,
        "checks": per_check,
    }
    if missing_files:
        summary["missing"] = missing_files
        if not relevant:
            summary.update(ok=False, error="None of the requested files exist.")
    if unsupported_overlay_files:
        summary["unsupported_overlay_files"] = unsupported_overlay_files
    if unchecked_scope_files:
        summary["unchecked_scope_files"] = unchecked_scope_files
    if validators_ran and submod_root is not None:
        summary["validator_root"] = "base"
    if suppressed_total:
        summary["suppressed_mod_wide"] = suppressed_total
        summary["suppression_source"] = SUPPRESSION_SOURCE
    if not counts_only:
        summary["issues"] = issues_capped

        # Keep a useful prefix of diagnostics when the byte budget is tighter
        # than the caller's issue limit. enforce_budget() drops the whole array
        # once it is oversized, which would hide every consumer location.
        def clipped(count: int) -> dict:
            return {**summary, "truncated": True, "issues": issues_capped[:count]}

        summary = fit_prefix(summary, len(issues_capped), clipped)

    return enforce_budget(
        summary,
        heavy_keys=("issues", "unsupported_overlay_files", "unchecked_scope_files", "missing"),
    )


_GIT_SCOPE_TIMEOUT = 15
_GIT_SCOPE_REASON_BYTES = 500
_GIT_SCOPE_STDERR_BYTES = 1_000


def _split_utf8_prefix_length(encoded: bytes, tail_start: int, tail_bytes: bytes) -> int:
    """Bytes at the tail's start that finish a codepoint split at its byte boundary."""
    for prefix_length in range(1, min(3, tail_start) + 1):
        prefix = encoded[tail_start - prefix_length : tail_start]
        try:
            prefix.decode("utf-8")
        except UnicodeDecodeError as exc:
            if exc.reason != "unexpected end of data" or exc.end != len(prefix):
                continue
            partial = prefix[exc.start :]
            for tail_length in range(1, min(3, len(tail_bytes)) + 1):
                try:
                    (partial + tail_bytes[:tail_length]).decode("utf-8")
                except UnicodeDecodeError:
                    continue
                return tail_length
    return 0


def _scope_text(value: object, max_bytes: int, *, tail: bool = False) -> str:
    """Convert subprocess output to a bounded, UTF-8-safe string."""
    if tail:
        encoded = (
            value
            if isinstance(value, bytes)
            else str(value or "").encode("utf-8", errors="replace")
        )
        tail_start = max(0, len(encoded) - max_bytes)
        tail_bytes = encoded[tail_start:]
        offset = _split_utf8_prefix_length(encoded, tail_start, tail_bytes)
        tail_text = tail_bytes[offset:].decode("utf-8", errors="replace")
        # Replacements for malformed internal bytes can expand the decoded
        # tail. Trim from its front so the most recent stderr remains visible.
        while len(tail_text.encode("utf-8")) > max_bytes:
            tail_text = tail_text[1:]
        return tail_text
    text = value.decode("utf-8", errors="replace") if isinstance(value, bytes) else str(value or "")
    return clip_utf8(text, max_bytes)[0]


class GitScopeError(RuntimeError):
    """A Git command failed while resolving the files a lint run should inspect."""

    def __init__(
        self,
        *,
        mode: str,
        command: Sequence[str],
        reason: str,
        exit_code: Optional[int] = None,
        stderr: object = "",
    ) -> None:
        self.mode = mode
        self.command = tuple(command)
        self.reason = _scope_text(reason, _GIT_SCOPE_REASON_BYTES)
        self.exit_code = exit_code
        self.stderr_tail = _scope_text(stderr, _GIT_SCOPE_STDERR_BYTES, tail=True)
        super().__init__(self.reason)

    def as_dict(self) -> dict:
        """Return a bounded scope-discovery error for the MCP response."""
        return {
            "mode": self.mode,
            "command": list(self.command),
            "exit_code": self.exit_code,
            "reason": self.reason,
            "stderr_tail": self.stderr_tail,
        }


def _run_git_scope(
    mode: str,
    args: list[str],
    mod_root: Path,
    submod_root: Optional[Path],
) -> str:
    """Run one Git scope-discovery command and return its stdout, or raise a structured error."""
    try:
        stdout = run_git(args, cwd=submod_root or mod_root, timeout=_GIT_SCOPE_TIMEOUT)
    except GitError as exc:
        raise GitScopeError(
            mode=mode,
            command=exc.command,
            reason=exc.reason,
            exit_code=exc.exit_code,
            stderr=exc.stderr,
        ) from exc
    try:
        return stdout.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise GitScopeError(
            mode=mode,
            command=["git", *args],
            reason=f"Git output is not valid UTF-8: {exc}",
            exit_code=0,
        ) from exc


def _staged_files(mod_root: Path, submod_root: Optional[Path] = None) -> list[str]:
    """Staged files in the active worktree's git index; renames list both paths."""
    stdout = _run_git_scope(
        "staged",
        ["diff", "--name-only", "-z", "--cached", "--no-renames"],
        mod_root,
        submod_root,
    )
    return [path for path in stdout.split("\0") if path]


def _changed_files(
    mod_root: Path,
    submod_root: Optional[Path] = None,
    *,
    removed: Optional[list[str]] = None,
) -> list[str]:
    """Every file `git status` reports — staged, unstaged, and untracked.

    Parses `git status --porcelain -z` (NUL-terminated, so paths with spaces or
    non-ASCII arrive verbatim instead of C-quoted).
    `--untracked-files=all` lists files inside untracked directories
    individually; without it git collapses them to `?? dir/` and the files
    never reach the per-check filters.
    For renames the **new** path is returned (with `-z` it comes first, the old
    path follows as its own NUL-terminated entry).
    Deletions are skipped — there's nothing to lint for a removed file. When
    `removed` is supplied, deleted paths and rename sources are appended there
    for validators whose context can change when a file disappears.
    A Git failure raises `GitScopeError`; a successful empty status is a valid no-op.
    """
    stdout = _run_git_scope(
        "changed",
        ["status", "--porcelain", "-z", "--untracked-files=all"],
        mod_root,
        submod_root,
    )

    files: list[str] = []
    seen: set = set()
    entries = iter(stdout.split("\0"))
    for raw in entries:
        if len(raw) < 4:
            continue
        status = raw[:2]
        path = raw[3:]
        if "R" in status or "C" in status:
            old_path = next(entries, None)
            if "R" in status and removed is not None and old_path:
                removed.append(old_path)
        # Skip deletions; nothing to lint.
        if status.strip() == "D":
            if removed is not None and path:
                removed.append(path)
            continue
        if path and path not in seen:
            seen.add(path)
            files.append(path)
    return files
