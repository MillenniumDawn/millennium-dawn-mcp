"""Encoding compliance check.

Per `Millennium-Dawn/.claude/rules/general-rules.md`:
  * `.txt` files must be UTF-8 **without** BOM (`EF BB BF`)
  * `.yml` files in `localisation/` must be UTF-8 **with** BOM

Walks the configured scan paths and reports every violation with the actual vs.
expected state. Returns `{ok, violations: [...], counts}`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from ..content_registry import ENCODING_TEXT_DIRS, ENCODING_YML_DIRS
from ..util.encoding import UTF8_BOM
from ..util.pathing import resolve_scope_file, roots_for
from ..util.response import coerce_int, enforce_budget, paginate

# Subdirectories to walk. Other paths (resources/, .claude/, tools/) are excluded
# because they're not subject to the engine's encoding rules.
_TXT_DIRS = ENCODING_TEXT_DIRS
_YML_DIRS = ENCODING_YML_DIRS


def check_encoding(
    mod_root: Path,
    *,
    files: Optional[list[str]] = None,
    submod_root: Optional[Path] = None,
    limit: int | float | str | None = 200,
    offset: int | float | str | None = 0,
) -> dict:
    """Verify BOM rules across the mod (or a specific file list).

    Args:
      files — explicit mod-relative paths to check; if omitted, walks the standard dirs
      limit — maximum violations to return
      offset — number of violations to skip before returning the page

    Returns: `{ok, checked, total, returned, truncated, violations, counts}` where
        violations is [{file, expected: "no-bom" | "bom", actual: "no-bom" | "bom"}, ...]
    """
    try:
        limit = coerce_int(limit, name="limit", default=200)
        offset = coerce_int(offset, name="offset", default=0)
    except ValueError as exc:
        return enforce_budget({"ok": False, "error": str(exc)})

    roots = roots_for(mod_root, None, submod_root)
    targets: list[Path] = []
    target_relpaths: dict[Path, str] = {}
    seen_relpaths: set[str] = set()
    missing: list[str] = []
    if files is not None:
        for f in files:
            found = resolve_scope_file(f, mod_root, None, submod_root)
            if found is None or not found.is_file():
                missing.append(f)
                continue
            rel = next(
                found.relative_to(root.resolve()).as_posix()
                for root in roots
                if found.is_relative_to(root.resolve())
            )
            if rel in seen_relpaths:
                continue
            seen_relpaths.add(rel)
            targets.append(found)
            target_relpaths[found] = rel
        if missing and not targets:
            return enforce_budget(
                {"ok": False, "error": "None of the requested files exist.", "missing": missing},
                heavy_keys=("missing",),
            )
    else:
        for root in roots:
            for sub in (*_TXT_DIRS, *_YML_DIRS):
                suffix = "*.yml" if sub in _YML_DIRS else "*.txt"
                d = root / sub
                if not d.is_dir():
                    continue
                for path in d.rglob(suffix):
                    if not path.is_file():
                        continue
                    rel = path.relative_to(root).as_posix()
                    if rel in seen_relpaths:
                        continue
                    seen_relpaths.add(rel)
                    targets.append(path)
                    target_relpaths[path] = rel

    violations: list[dict] = []
    unreadable: list[str] = []
    for path in targets:
        try:
            with open(path, "rb") as fh:
                head = fh.read(3)
        except OSError:
            unreadable.append(target_relpaths[path])
            continue

        has_bom = head == UTF8_BOM
        # Both target sources (explicit `files=` and the roots walk) populate
        # this map, so every target has a relpath by construction.
        resolved_rel = target_relpaths[path]

        if path.suffix.lower() == ".txt" and has_bom:
            violations.append({"file": resolved_rel, "expected": "no-bom", "actual": "bom"})
        elif (
            path.suffix.lower() == ".yml"
            and resolved_rel.startswith("localisation/")
            and not has_bom
        ):
            violations.append({"file": resolved_rel, "expected": "bom", "actual": "no-bom"})

    violation_page, truncated, total = paginate(violations, offset=offset, limit=limit)
    checked = len(targets) - len(unreadable)
    result: dict = {"missing": missing} if missing else {}
    if unreadable:
        result["unreadable"] = unreadable
        if not checked:
            result["error"] = "None of the requested files could be read."
    output = enforce_budget(
        {
            **result,
            "ok": not unreadable or checked > 0,
            "checked": checked,
            "total": total,
            "returned": len(violation_page),
            "truncated": truncated,
            "violations": violation_page,
            "counts": {
                "files_checked": checked,
                "violations": total,
            },
        },
        heavy_keys=("violations", "missing", "unreadable"),
    )
    if "violations_dropped" in output:
        output.update(returned=0, truncated=True)
    return output
