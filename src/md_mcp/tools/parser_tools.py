"""Parser tools — direct AST access for the agent.

Two tools: `parse_file` (read a path) and `parse_string` (parse a snippet). Output is
a tagged-union JSON structure (`{kind: scalar|block|symbol, ...}`) so the agent can
inspect or modify it without needing to know paradox-script syntax.

`parse_file` guards against blowing the output cap on massive files (vanilla event
files run to multiple MB). Past `max_bytes`, it refuses and tells the agent to use
a `resolve_*` tool instead, which returns just the target block.

`parse_file` only reads regular `.txt`/`.gfx` files under `mod_root` or `vanilla_path`;
see `_resolve_path` for the containment check.
"""

from __future__ import annotations

from pathlib import Path

from ..paradox import parse_string as _parse_string_impl
from ..paradox.parser import iter_top_level_nodes
from ..paradox.schema import to_json_with_lines
from ..util.encoding import read_text
from ..util.pathing import PathAccessError, is_under_vanilla, roots_for, validate_user_path
from ..util.response import BUDGET_BYTES, enforce_budget, fit_prefix

_DEFAULT_MAX_BYTES = 500_000
_ALLOWED_EXTENSIONS = frozenset({".txt", ".gfx"})


def parse_file_tool(
    path: str,
    mod_root: Path,
    vanilla_path: Path | None = None,
    *,
    submod_root: Path | None = None,
    max_bytes: int = _DEFAULT_MAX_BYTES,
    top_level_only: bool = False,
) -> dict:
    """Parse a `.txt`/`.gfx` file under the configured content roots.

    `path` may be absolute or relative; relative paths resolve submod-first, then
    `mod_root`, then `vanilla_path`. Rejects paths that resolve outside all
    roots (including `..` traversal and symlink escapes), non-regular files, and
    unsupported extensions.

    Args:
      max_bytes       — refuse files larger than this (returns ok=False with hint).
                        Set to 0 to disable the guard. Not applied to top_level_only.
      top_level_only  — return only the kind/name of each top-level node (no children),
                        a compact map for orienting in a large file. Keeps the
                        nodes that fit the budget, with top_level_total/_truncated.
    """
    try:
        resolved = _resolve_path(path, mod_root, vanilla_path, submod_root)
    except PathAccessError as e:
        return {"ok": False, "error": str(e)}

    try:
        size = resolved.stat().st_size
    except OSError as e:
        return {"ok": False, "error": f"Could not stat {resolved}: {e}"}

    # The top-level map is the compact view for large files, so it skips the size guard.
    if max_bytes and size > max_bytes and not top_level_only:
        return {
            "ok": False,
            "error": (
                f"File is {size} bytes (> max_bytes={max_bytes}). Use resolve_focus/"
                "resolve_event/resolve_decision/resolve_idea for a single block, or "
                "raise max_bytes if you really need the whole AST."
            ),
            "path": str(resolved),
            "size": size,
        }

    # Vanilla files parse with EOF recovery; mod files stay strict.
    # pi-lens-ignore: python-path-traversal
    text = read_text(resolved)
    try:
        if top_level_only:
            return _top_level_page(text, resolved, size, is_under_vanilla(resolved, vanilla_path))
        root = _parse_string_impl(
            text,
            error_prefix=f"In file {resolved}:\n",
            close_blocks_at_eof=is_under_vanilla(resolved, vanilla_path),
        )
    except Exception as e:
        return {"ok": False, "error": str(e), "path": str(resolved)}

    return enforce_budget(
        {
            "ok": True,
            "path": str(resolved),
            "size": size,
            "root": to_json_with_lines(root, text),
        },
        heavy_keys=("root",),
    )


def _top_level_page(text: str, resolved: Path, size: int, recover_eof: bool) -> dict:
    top: list[dict] = []
    total = 0
    min_page_chars = 0
    line = 1
    previous_start = 0
    for node in iter_top_level_nodes(
        text, error_prefix=f"In file {resolved}:\n", close_blocks_at_eof=recover_eof
    ):
        total += 1
        # The name plus two braces is a lower bound on the serialized row size.
        # Keep validating and counting after the output prefix can no longer fit.
        if min_page_chars > BUDGET_BYTES:
            continue
        min_page_chars += len(node.name or "") + 2
        if min_page_chars > BUDGET_BYTES:
            continue
        token = node.name_token
        if token is not None:
            line += text.count("\n", previous_start, token.start)
            previous_start = token.start
        top.append({"name": node.name, "line": line if token is not None else 1})

    def page(n: int) -> dict:
        return {
            "ok": True,
            "path": str(resolved),
            "size": size,
            "top_level_total": total,
            "top_level_truncated": n < total,
            "top_level": top[:n],
        }

    return enforce_budget(fit_prefix(page(len(top)), len(top), page), heavy_keys=("top_level",))


def parse_string_tool(text: str) -> dict:
    """Parse a snippet of paradox script. Useful for validating generator output."""
    try:
        root = _parse_string_impl(text)
    except Exception as e:
        return {"ok": False, "error": str(e)}
    return enforce_budget(
        {"ok": True, "root": to_json_with_lines(root, text)},
        heavy_keys=("root",),
    )


def _resolve_path(
    path: str,
    mod_root: Path,
    vanilla_path: Path | None,
    submod_root: Path | None = None,
) -> Path:
    """Resolve `path` to a regular `.txt`/`.gfx` file under the content roots.

    Delegates to the shared containment check in `util.pathing`; raises
    `PathAccessError` for anything outside the roots, a non-regular file, or an
    unsupported extension.
    """
    roots = roots_for(mod_root, vanilla_path, submod_root)
    return validate_user_path(path, roots, extensions=_ALLOWED_EXTENSIONS, require_file=True)
