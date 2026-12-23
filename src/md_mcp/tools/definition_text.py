"""`show_definition`: the source text of any indexed definition in one call.

The `resolve_*` tools return where a definition lives; this returns the block
itself, sliced from the file with its comments and formatting, so an agent does
not need a second read. The block is anchored to the index record's line, so a
duplicate id shows the definition the index picked.
"""

from __future__ import annotations

import sys
from typing import Iterator, Optional

from ..config import Settings
from ..content_registry import CONTENT_TYPES
from ..indexes import GenericTxtIndex
from ..paradox.ast_cache import parse_cached
from ..paradox.nodes import Node, symbol_or_str
from ..resources import _slice_node
from ..util.line_numbers import line_starts, pos_to_line
from ..util.pathing import is_under_vanilla, resolve_scope_file
from ..util.response import bounded_text, coerce_int, enforce_budget
from .resolver_tools import _miss

# Kind name -> index attribute. Localisation values are not script blocks; use resolve_loc.
DEFINITION_KINDS: dict[str, str] = {
    **{
        content.name: content.index_attribute
        for content in CONTENT_TYPES
        if content.index_attribute and content.name not in ("loc", "gfx")
    },
    "sprite": "gfx_index",
}
# Kinds that share one index, told apart by the record's kind.
_SHARED_INDEX_KINDS = {"oob", "division_template"}
# Kinds whose definition is a whole file rather than one block in it.
_WHOLE_FILE_KINDS = {"country_history", "oob"}
# Kinds named by a field of the block; every other block is named by its own key.
_ID_FIELDS = {"focus": "id", "event": "id", "sprite": "name", "division_template": "name"}


def show_definition_tool(
    kind: str,
    id: str,
    settings: Settings,
    indexes: dict[str, GenericTxtIndex],
    offset: int | float | str | None = None,
) -> dict:
    """Return the source text of one indexed definition, paged by character offset."""
    try:
        start = coerce_int(offset, name="offset", default=0)
    except ValueError as exc:
        return enforce_budget({"ok": False, "error": str(exc)})
    attribute = DEFINITION_KINDS.get(kind)
    if attribute is None:
        return enforce_budget(
            {
                "ok": False,
                "error": f"Unknown kind {kind!r:.100}. Use one of: {', '.join(DEFINITION_KINDS)}",
            }
        )
    index = indexes[attribute]
    record = index.resolve(id)
    if record is None or (kind in _SHARED_INDEX_KINDS and record["kind"] != kind):
        return enforce_budget(
            _miss(index, {"ok": False, "kind": kind, "id": id, "error": "Not found"})
        )

    located = {"ok": True, "kind": kind, "id": id, "file": record["file"]}
    path = resolve_scope_file(
        record["file"], settings.mod_root, settings.vanilla_path, settings.submod_root
    )
    if path is None:
        return {**located, "ok": False, "error": "Indexed file is no longer on disk"}
    try:
        # path is constrained to the configured content roots.
        # pi-lens-ignore: python-path-traversal
        text, root = parse_cached(
            path, close_blocks_at_eof=is_under_vanilla(path, settings.vanilla_path)
        )
    except Exception as exc:
        return enforce_budget({**located, "ok": False, "error": f"Could not parse file: {exc}"})

    if kind in _WHOLE_FILE_KINDS:
        body, first, last = text, 1, max(1, text.count("\n") + (not text.endswith("\n")))
    else:
        starts = line_starts(text)
        line = record.get("line")
        node = _node_on_line(root, starts, line, record.get("name", id), _ID_FIELDS.get(kind))
        if node is None:
            return enforce_budget(
                {
                    **located,
                    "ok": False,
                    "line": line,
                    "error": "This id does not start on the indexed line; the index may be stale",
                }
            )
        body = _slice_node(text, node)
        assert node.name_token is not None and node.value_end_token is not None
        first = pos_to_line(node.name_token.start, starts)
        last = pos_to_line(node.value_end_token.end - 1, starts)
    return bounded_text({**located, "line": first, "end_line": last}, body, offset=start)


def _node_on_line(
    root: Node, starts: list[int], line: Optional[int], ident: str, field: Optional[str]
) -> Optional[Node]:
    """The one node on `line` whose name, or `field` value, is `ident`; None if none or several."""
    if not line or line > len(starts):
        return None
    end = starts[line] if line < len(starts) else sys.maxsize
    found = [
        node
        for node in _nodes_starting_between(root, starts[line - 1], end)
        if (symbol_or_str(node.get(field)) if field else node.name) == ident
    ]
    return found[0] if len(found) == 1 else None


def _nodes_starting_between(node: Node, begin: int, end: int) -> Iterator[Node]:
    """Nodes whose name starts in [begin, end), outermost first; skips subtrees before `begin`."""
    for child in node.children():
        name, last = child.name_token, child.value_end_token
        if name is None:
            continue
        if name.start >= end:
            break
        if last is not None and last.end <= begin:
            continue
        if name.start >= begin:
            yield child
        yield from _nodes_starting_between(child, begin, end)
