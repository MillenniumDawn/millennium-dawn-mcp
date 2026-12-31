"""Read-only branch changelog checks against committed blobs, not the working tree."""

from __future__ import annotations

import difflib
import re
from pathlib import Path

from ..analysis.diff_summary import GIT_TIMEOUT_READ, branch_changes, merge_base
from ..content_registry import classify_content_path
from ..util.git import GitError, run_git
from ..util.response import enforce_budget, fit_prefix, paginate
from .lint_fixers import _load_changelog_core

_CHANGELOG = "Changelog.txt"
# The registry covers IDs, but game assets and some script folders have no index.
_GAME_DIRS = (
    "common/",
    "gfx/",
    "interface/",
    "map/",
    "music/",
    "portraits/",
    "sound/",
    "tutorial/",
)


def _classify_changes(changes: list[dict[str, str]]) -> tuple[int, bool, list[dict]]:
    game_files = 0
    changed = False
    items = []
    for change in changes:
        game = False
        for path in (change["old_path"], change["new_path"]):
            if not path:
                continue
            kind = classify_content_path(path)
            if (
                kind not in ("other", "tools", "claude")
                or path.startswith(_GAME_DIRS)
                or ("/" not in path and path.endswith(".mod"))
            ):
                game = True
            if path == _CHANGELOG:
                changed = True
            elif path.startswith("resources/"):
                items.append({"kind": "resources", "path": path})
            elif (
                kind == "loc"
                and path.endswith(".yml")
                and not path.startswith("localisation/english/")
            ):
                items.append({"kind": "non_english", "path": path})
        game_files += game
    return game_files, changed, items


def _read_changelog(root: Path, rev: str) -> list[str]:
    listing = run_git(
        ["ls-tree", "--end-of-options", rev, "--", _CHANGELOG], cwd=root, timeout=GIT_TIMEOUT_READ
    )
    if not listing:
        return []
    raw = run_git(["cat-file", "blob", f"{rev}:{_CHANGELOG}"], cwd=root, timeout=GIT_TIMEOUT_READ)
    return raw.decode("utf-8").splitlines(keepends=True)


def _preview(mod_root: Path, before: list[str], lines: list[str], items: list[dict]) -> dict:
    if not lines:
        return {
            "version": None,
            "current_entries": 0,
            "misplaced_entries": 0,
            "fix_would_change": False,
            "duplicates_removed": 0,
        }
    if any(re.match(r"^(?:<<<<<<< |\|{7} |=======\s*$|>>>>>>> )", line) for line in lines):
        raise ValueError("Resolve changelog conflict markers before sorting.")
    core = _load_changelog_core(mod_root)
    top = core.top_version(lines)
    version = next((s for s in top if core.VERSION_RE.match(s.lstrip("\ufeff"))), None)
    start = top.index(version) + 1 if version else len(top)
    # Moving or reformatting an old bullet is not a new entry.
    known = {core.clean_entry(line) for line in before if core.ENTRY_RE.match(line)}
    current = misplaced = 0
    for number, line in enumerate(lines, 1):
        if not core.ENTRY_RE.match(line) or not line.strip().removeprefix("-").strip():
            continue
        entry = core.clean_entry(line)
        if entry in known:
            continue
        known.add(entry)
        in_version = start < number <= len(top)
        if in_version:
            current += 1
        else:
            misplaced += 1
        items.append(
            {"kind": "entry" if in_version else "misplaced", "line": number, "text": line.strip()}
        )

    cleaned, removed = core.clean_lines(lines)
    fixed = core.order_lines(cleaned)
    for diff in difflib.unified_diff(lines, fixed, _CHANGELOG, _CHANGELOG, n=0):
        items.append({"kind": "fix", "text": diff.rstrip("\r\n")})
    return {
        "version": version.lstrip("\ufeff").strip() if version else None,
        "current_entries": current,
        "misplaced_entries": misplaced,
        "fix_would_change": fixed != lines,
        "duplicates_removed": len(removed),
    }


def changelog_preflight(
    mod_root: Path,
    *,
    base: str = "main",
    submod_root: Path | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """Report whether base...HEAD adds a current-version entry and preview upstream --fix."""
    root = submod_root or mod_root
    changes = branch_changes(root, base)
    if isinstance(changes, dict):
        return enforce_budget(changes)
    game_files, changed, items = _classify_changes(changes)
    flagged = len(items)
    try:
        lines = _read_changelog(root, "HEAD")
        before = _read_changelog(root, merge_base(root, base)) if changed and lines else lines
        preview = _preview(mod_root, before, lines, items)
        page, truncated, total = paginate(items, offset, limit)
    except (GitError, ImportError, AttributeError, OSError, ValueError) as exc:
        return enforce_budget({"ok": False, "error": f"Changelog preflight failed: {exc}"})
    result = {
        "ok": True,
        "base": base,
        "game_files": game_files,
        "required": bool(game_files),
        "changelog_changed": changed,
        "has_entry": bool(preview["current_entries"]),
        "flagged_paths": flagged,
        **preview,
        "total": total,
        "returned": len(page),
        "truncated": truncated,
        "items": page,
    }
    bounded = fit_prefix(
        result, len(page), lambda n: {**result, "items": page[:n], "returned": n, "truncated": True}
    )
    return enforce_budget(bounded, heavy_keys=("items",))
