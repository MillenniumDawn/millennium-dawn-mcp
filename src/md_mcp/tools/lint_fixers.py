"""String-returning wrappers for the upstream lint fixers.

`Millennium-Dawn/tools/linting/fix_*.py` only run in pre-commit, so hook-less
edits bypass them entirely. This module exposes their cores as one in-memory
tool: give content or a mod-relative path, get the fixed text plus a change
summary. The server never writes mod files (CLAUDE.md rule 2) — the caller
writes the returned `txt` via Edit/Write.

Upstream pieces imported in-process (underscore API, same brittleness class as
validator `_issues`; keep both sides in mind when upstream refactors):

  * `fix_styling.fix_line`          — per-line styling fixes
  * `fix_loc_yaml.check_line` / `fix_line` — per-line loc YAML fixes
  * `check_common_mistakes._find_focus_log_mismatches` /
    `_find_decision_log_mismatches` — log-id detection (shared with the checker)
  * `check_changelog.check_lines` / `order_lines` — changelog validation and ordering
  * `cleanup_or.simplify_or_block` / `simplify_and_block` — OR/AND wrapper removal,
    counted with the `find_*` detectors the checker shares

`fix_line_endings` has no importable core (its only entry point writes files),
so its CRLF→LF byte transform is reimplemented inline.
"""

from __future__ import annotations

import io
import re
from pathlib import Path
from types import ModuleType
from typing import Optional

from ..util.encoding import UTF8_BOM
from ..util.pathing import PathAccessError, roots_for, validate_user_path
from ..util.response import bounded_text, coerce_int, enforce_budget
from ..util.upstream_modules import UpstreamModules
from ..validators.attribution import normalize_path

FIXERS: tuple[str, ...] = (
    "styling",
    "loc_yaml",
    "line_endings",
    "log_ids",
    "changelog",
    "event_option_logs",
    "cleanup_or",
)

# fix_log_ids only rewrites inside these directories (upstream _finder_for).
LOG_ID_SCOPES: tuple[str, ...] = ("common/national_focus/", "common/decisions/")

_UPSTREAM_MODULES: tuple[str, ...] = (
    "shared_utils",
    "fix_styling",
    "fix_loc_yaml",
    "check_common_mistakes",
    "check_changelog",
    "cleanup_or",
)

# Per-fixer import sets: line_endings needs nothing upstream, and a broken
# check_common_mistakes shouldn't take styling down with it.
_UPSTREAM_IMPORTS: dict[str, tuple[str, ...]] = {
    "styling": ("shared_utils", "fix_styling"),
    "loc_yaml": ("fix_loc_yaml",),
    "log_ids": ("check_common_mistakes",),
    "line_endings": (),
    "changelog": ("check_changelog",),
    "event_option_logs": (),
    "cleanup_or": ("shared_utils", "cleanup_or"),
}

_UPSTREAM = UpstreamModules("linting", _UPSTREAM_MODULES)
_EVENTS_VALIDATION = UpstreamModules("validation", ("validate_events",))


def _load_fixer_modules(mod_root: Path, fixer: str) -> dict[str, ModuleType]:
    """Import the upstream cores a fixer needs, re-importing on mod_root change."""
    names = _UPSTREAM_IMPORTS[fixer]
    return _UPSTREAM.load(mod_root, names) if names else {}


def _load_changelog_core(mod_root: Path) -> ModuleType:
    """Load the upstream changelog helpers through the shared per-root loader."""
    return _load_fixer_modules(mod_root, "changelog")["check_changelog"]


def fix_lint_tool(
    mod_root: Path,
    *,
    fixer: str,
    path: Optional[str] = None,
    content: Optional[str] = None,
    submod_root: Optional[Path] = None,
    offset: int | float | str | None = None,
) -> dict:
    """Apply one upstream lint fixer in-memory and return the fixed text.

    Args:
        fixer   — `styling` | `loc_yaml` | `line_endings` | `log_ids` | `changelog`
                  | `event_option_logs` | `cleanup_or`
        path    — mod-relative path, read from `submod_root` first when set.
                  Source when `content` is omitted; always
                  required for `log_ids` and `event_option_logs` (scope
                  detection is path-based); `loc_yaml` is restricted to .yml
                  (its tab→space rewrite corrupts .txt), `styling` and
                  `cleanup_or` to .txt. Pure metadata when `content` is
                  supplied, except that `cleanup_or` refuses paths under
                  upstream's excluded directories.
        content — text to fix; no file access at all when given.
        offset  — character offset into the fixed text, to page a long result.
    """
    if fixer not in FIXERS:
        return {"ok": False, "error": f"Unknown fixer '{fixer}'. Valid: {list(FIXERS)}"}
    try:
        start = None if offset is None else coerce_int(offset, name="offset", default=0)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    norm_path = normalize_path(path) if path else None
    if content is None and norm_path is None:
        return {"ok": False, "error": "Provide content= or path=."}
    if fixer in {"log_ids", "event_option_logs"} and norm_path is None:
        return {
            "ok": False,
            "error": f"fixer={fixer} requires path= (scope detection is path-based)",
        }
    if (
        fixer == "event_option_logs"
        and norm_path is not None
        and not norm_path.startswith("events/")
    ):
        return {"ok": False, "error": "fixer=event_option_logs only applies to events/ files"}

    raw: bytes
    if content is not None:
        source = "content"
        had_bom = content.startswith("\ufeff")
        raw = (content[1:] if had_bom else content).encode("utf-8")
    else:
        source = "path"
        assert norm_path is not None  # guaranteed by the checks above
        if fixer == "loc_yaml" and not norm_path.endswith(".yml"):
            return {
                "ok": False,
                "error": f"fixer=loc_yaml only applies to .yml files, got {norm_path}",
            }
        if fixer in {"styling", "cleanup_or"} and not norm_path.endswith(".txt"):
            return {
                "ok": False,
                "error": f"fixer={fixer} only applies to .txt files, got {norm_path}",
            }
        if fixer == "changelog" and norm_path.casefold() != "changelog.txt":
            return {
                "ok": False,
                "error": f"fixer=changelog only applies to Changelog.txt, got {norm_path}",
            }
        try:
            roots = roots_for(mod_root, None, submod_root)
            resolved = validate_user_path(norm_path, roots, require_file=True)
        except PathAccessError as e:
            return {"ok": False, "error": str(e)}
        try:
            raw = resolved.read_bytes()
        except OSError as exc:
            return {"ok": False, "error": f"Could not read {norm_path}: {exc.strerror or exc}"}
        had_bom = raw.startswith(UTF8_BOM)
        if had_bom:
            raw = raw[len(UTF8_BOM) :]

    result: dict = {
        "ok": True,
        "fixer": fixer,
        "file": norm_path,
        "source": source,
    }
    if had_bom:
        result["had_bom"] = True

    try:
        modules = _load_fixer_modules(mod_root, fixer)
    except ImportError as e:
        return {
            "ok": False,
            "fixer": fixer,
            "error": (
                f"Upstream fixer modules not found under {mod_root}/tools ({e}); "
                f"is the mod root a Millennium-Dawn checkout with tools/linting?"
            ),
        }

    if fixer == "line_endings":
        return _finish_line_endings(result, raw, start)

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        return _decode_error(norm_path, e)

    if fixer == "log_ids":
        assert norm_path is not None
        return _fix_log_ids(result, modules, text, norm_path, start)
    if fixer == "event_option_logs":
        assert norm_path is not None
        try:
            detector = _EVENTS_VALIDATION.load(mod_root, ("validate_events",))["validate_events"]
            findings = detector.find_option_logs_without_effects(text)
        except (ImportError, AttributeError) as e:
            return {
                "ok": False,
                "fixer": fixer,
                "error": f"Upstream event detector unavailable: {e}",
            }
        lines = text.splitlines(keepends=True)
        remove = {line for _, line in findings if 1 <= line <= len(lines)}
        for number in remove:
            if not re.fullmatch(
                r'\s*log\s*=\s*(?:"(?:\\.|[^"\\])*"|[^\s#{}]+)\s*(?:\#[^\r\n]*)?(?:\r?\n)?',
                lines[number - 1],
            ):
                return {
                    "ok": False,
                    "fixer": fixer,
                    "error": (
                        f"Refusing to remove log on line {number}: it shares a line "
                        "with other source text."
                    ),
                }
        fixed = "".join(line for number, line in enumerate(lines, 1) if number not in remove)
        summary = {"removed_log_lines": len(remove)}
        return _finish(result, text, fixed, len(remove), summary, [], start)
    if fixer == "cleanup_or":
        return _fix_cleanup_or(result, modules["cleanup_or"], text, norm_path, mod_root, start)
    if fixer == "changelog":
        fixed = "".join(modules["check_changelog"].order_lines(text.splitlines(keepends=True)))
        return _finish(result, text, fixed, int(fixed != text), {}, [], start)
    if fixer == "styling":
        fixed, fixes, summary, warnings = _fix_styling(modules, text)
    else:
        fixed, fixes, summary, warnings = _fix_loc_yaml(modules, text)
    return _finish(result, text, fixed, fixes, summary, warnings, start)


def _decode_error(file: Optional[str], e: UnicodeDecodeError) -> dict:
    """Strict decode failure — never fix around U+FFFD-substituted bytes."""
    where = f" in {file}" if file else ""
    return {
        "ok": False,
        "error": (
            f"Invalid UTF-8 at byte {e.start} ({e.reason}){where}; refusing to "
            f"fix around bad bytes — run check_encoding or lint first."
        ),
    }


def _fix_styling(
    modules: dict[str, ModuleType],
    text: str,
) -> tuple[str, int, dict, list[str]]:
    """Per-line styling fixes, mirroring upstream fix_file's line loop."""
    fix_line = modules["fix_styling"].fix_line
    strip_inline_comment = modules["shared_utils"].strip_inline_comment

    lines = text.split("\n")
    fixed_lines: list[str] = []
    total_fixes = 0
    lines_fixed = 0
    warnings: list[str] = []

    for line_num, line in enumerate(lines, 1):
        fixed, fixes = fix_line(line)
        total_fixes += fixes
        if fixes:
            lines_fixed += 1
        fixed_lines.append(fixed)

        if '"' in line and not line.strip().startswith("#"):
            code = strip_inline_comment(line) if "#" in line else line
            if code.count('"') % 2 == 1:
                warnings.append(f"line {line_num}: possible missing quotation mark")

    while fixed_lines and fixed_lines[-1] == "":
        fixed_lines.pop()
    fixed_lines.append("")

    # Upstream displays at most 50 unfixable issues; an unbounded list here
    # could crowd the fixed text out of the response budget.
    if len(warnings) > 50:
        warnings = [*warnings[:50], f"... and {len(warnings) - 50} more"]

    summary = {"lines_fixed": lines_fixed, "line_fixes": total_fixes}
    return "\n".join(fixed_lines), total_fixes, summary, warnings


def _fix_loc_yaml(
    modules: dict[str, ModuleType],
    text: str,
) -> tuple[str, int, dict, list[str]]:
    """Per-line loc YAML fixes; counts come from upstream's own detector."""
    check_line = modules["fix_loc_yaml"].check_line
    fix_line = modules["fix_loc_yaml"].fix_line

    counts: dict[str, int] = {}
    fixed_lines: list[str] = []
    for i, line in enumerate(text.split("\n")):
        for _, issue_type, _desc in check_line(line, i + 1):
            counts[issue_type] = counts.get(issue_type, 0) + 1
        fixed_lines.append(fix_line(line))

    return "\n".join(fixed_lines), sum(counts.values()), counts, []


def _fix_cleanup_or(
    result: dict,
    core: ModuleType,
    text: str,
    norm_path: Optional[str],
    mod_root: Path,
    offset: Optional[int] = None,
) -> dict:
    """Upstream `cleanup_or.process_file` in memory: OR pass, then AND pass."""
    # Absolute, because upstream's abspath would resolve a relative path against the cwd.
    if norm_path is not None and core._is_excluded_path(
        str(mod_root / norm_path), repo_root=str(mod_root)
    ):
        return {
            "ok": False,
            "fixer": "cleanup_or",
            "error": (
                f"{norm_path} is under an excluded directory "
                f"({', '.join(sorted(core._EXCLUDED_DIRS))}); upstream never modifies it"
            ),
        }

    # Text-mode readlines like upstream: CRLF and lone CR become "\n"; form feed does not split.
    lines = io.StringIO(text, newline=None).readlines()
    try:
        or_lines = core.simplify_or_block(lines)
        new_lines = core.simplify_and_block(or_lines)
    except ValueError as e:
        # An unclosed `OR = {` makes upstream's rindex("}") raise; process_file crashes too.
        return {
            "ok": False,
            "fixer": "cleanup_or",
            "error": f"upstream cleanup_or could not process the input: {e}",
        }
    if new_lines == lines:
        # Upstream writes nothing when the normalized lists match, whatever the endings.
        return _finish(result, text, text, 0, {"or_blocks": 0, "and_blocks": 0}, [], offset)

    fixed = "".join(new_lines)
    if "\r\n" in text:
        # Upstream's atomic_write_text restores CRLF when the file had any.
        fixed = fixed.replace("\n", "\r\n")
    # The AND detector reads the OR pass output, where a collapsed OR can expose an AND.
    summary = {
        "or_blocks": len(core.find_single_condition_or_blocks(lines)),
        "and_blocks": len(core.find_redundant_and_blocks(or_lines)),
    }
    return _finish(result, text, fixed, sum(summary.values()), summary, [], offset)


def _finish(
    result: dict,
    original: str,
    fixed: str,
    fixes: int,
    summary: dict,
    warnings: list[str],
    offset: Optional[int] = None,
) -> dict:
    """Shape a styling/loc_yaml result. Fixers may detect problems they cannot
    rewrite (e.g. loc_yaml's missing_close_quote), so `changed` comes from a
    content comparison, not from the detection counts."""
    result["fixes"] = fixes
    result["summary"] = summary
    if warnings:
        result["warnings"] = warnings
    result["changed"] = fixed != original
    if not result["changed"]:
        return enforce_budget(result, heavy_keys=("txt", "warnings"))
    return bounded_text(result, fixed, heavy_keys=("txt", "warnings"), offset=offset)


def _finish_line_endings(result: dict, raw: bytes, offset: Optional[int] = None) -> dict:
    """CRLF→LF at byte level (upstream parity), then decode for the response."""
    count = raw.count(b"\r\n")
    result["changed"] = count > 0
    result["fixes"] = count
    result["summary"] = {"crlf_to_lf": count}
    if count == 0:
        return enforce_budget(result, heavy_keys=("txt", "warnings"))

    try:
        text = raw.replace(b"\r\n", b"\n").decode("utf-8")
    except UnicodeDecodeError as e:
        # The fix itself succeeded, but the caller can't use it as text.
        return {
            "ok": False,
            "fixer": result["fixer"],
            "file": result.get("file"),
            "error": (
                f"Invalid UTF-8 at byte {e.start} ({e.reason}); the CRLF→LF fix "
                f"applied but the file is not valid UTF-8 — run "
                f"tools/linting/fix_line_endings.py manually."
            ),
        }
    return bounded_text(result, text, heavy_keys=("txt", "warnings"), offset=offset)


def _fix_log_ids(
    result: dict,
    modules: dict[str, ModuleType],
    text: str,
    norm_path: str,
    offset: Optional[int] = None,
) -> dict:
    """Rewrite mismatched focus/decision log ids via upstream detection."""
    if "common/national_focus" in norm_path:
        kind = "focus"
    elif "common/decisions" in norm_path:
        kind = "decision"
    else:
        result.update(
            {
                "changed": False,
                "fixes": 0,
                "summary": {},
                "note": f"path outside fixer scope ({', '.join(LOG_ID_SCOPES)})",
            }
        )
        return enforce_budget(result, heavy_keys=("txt", "warnings"))

    finder = getattr(modules["check_common_mistakes"], f"_find_{kind}_log_mismatches")
    lines = text.splitlines(keepends=True)
    mismatches = finder(lines)
    if not mismatches:
        result.update({"changed": False, "fixes": 0, "summary": {f"{kind}_log_ids": 0}})
        return enforce_budget(result, heavy_keys=("txt", "warnings"))

    by_line: dict[int, list[tuple[int, int, str]]] = {}
    for line_idx, start, end, correct_id, _bad_token in mismatches:
        by_line.setdefault(line_idx, []).append((start, end, correct_id))

    for line_idx, spans in by_line.items():
        line = lines[line_idx]
        # Rightmost first, so earlier spans stay valid after length changes.
        for start, end, replacement in sorted(spans, reverse=True):
            line = line[:start] + replacement + line[end:]
        lines[line_idx] = line

    count = len(mismatches)
    result.update({"changed": True, "fixes": count, "summary": {f"{kind}_log_ids": count}})
    return bounded_text(result, "".join(lines), heavy_keys=("txt", "warnings"), offset=offset)
