"""MIO definitions. Keep include edges local so edits to a template need no child rebuild."""

from __future__ import annotations

from functools import partial

from ..paradox.nodes import Node, symbol_or_str
from ..paradox.schema import summarize_fields
from .base import ParsedTxtIndex
from .definitions import parse_named_blocks_file


def _mio_fields(node: Node, text: str) -> dict:
    changes = []
    for child in node.children():
        if child.name not in {"trait", "add_trait", "override_trait", "remove_trait"}:
            continue
        token = symbol_or_str(child.get("token")) or symbol_or_str(child)
        if token:
            changes.append((child.name, token))
        elif child.name == "remove_trait":
            changes.extend(("remove_trait", item.name) for item in child.children() if item.name)
    return {
        "include": symbol_or_str(node.get("include")),
        "gates": summarize_fields(node, text, "allowed", "visible", "available"),
        "delete": [
            item.name
            for block in node.get_all("delete_included_values")
            for item in block.children()
        ],
        "initial_trait": node.get("initial_trait") is not None,
        "trait_changes": changes,
    }


class MioIndex(ParsedTxtIndex):
    """Military industrial organizations by id, with their include, gates and trait changes."""

    cache_name = "mio"
    subdir = "common/military_industrial_organization/organizations"
    parser_fn = staticmethod(partial(parse_named_blocks_file, kind="mio", project=_mio_fields))
    track_parse_errors = True
