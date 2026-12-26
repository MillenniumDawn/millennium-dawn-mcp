"""Suggest a free grid slot for a new focus placed under an existing one.

Positions come from the same tree assembly and resolver as `focus_layout`, so a
slot is free in exactly the geometry that tool checks: no focus in its row less
than two columns away, which `focus_layout` reports as a spacing warning.
"""

from __future__ import annotations

import re
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional, Protocol

from ..indexes.base import resolve_root
from ..util.pathing import roots_for
from ..util.response import coerce_int, enforce_budget
from .focus_layout import load_tree_instances
from .focus_tree import SupportsFilesForTag, resolve_positions
from .text_cache import read_text

MAX_COUNT = 20
MAX_CHILDREN = 50
# Columns searched on each side of the parent before giving up on a row.
SEARCH_WIDTH = 60


class SupportsFocusLookup(SupportsFilesForTag, Protocol):
    """The slice of FocusIndex `suggest_focus_position` needs."""

    # pi-lens-ignore: no-ellipsis-body
    def resolve(self, key: Any) -> Optional[dict]:
        """The winning record for a focus id, or None."""
        ...


def suggest_focus_position(
    mod_root: Path,
    focus_index: Optional[SupportsFocusLookup],
    parent: str,
    *,
    file: Optional[str] = None,
    count: int | float | str | None = 3,
    below: int | float | str | None = 1,
    vanilla_path: Optional[Path] = None,
    submod_root: Optional[Path] = None,
) -> dict:
    """Free slots `below` rows under `parent`, nearest column first."""
    try:
        count = max(1, min(MAX_COUNT, coerce_int(count, name="count", default=3)))
        below = coerce_int(below, name="below", default=1)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if below < 1:
        return {"ok": False, "error": f"below must be at least 1, got {below}"}
    every_tree = not file
    if not file:
        record = focus_index.resolve(parent) if focus_index is not None else None
        if record is None:
            return enforce_budget({"ok": False, "parent": parent, "error": "Focus not found"})
        file = str(record["file"])

    loaded = load_tree_instances(mod_root, focus_index, None, file, vanilla_path, submod_root)
    if "error" in loaded:
        return loaded
    trees = _trees_with(parent, loaded["instances"])
    if (every_tree or not trees) and any(
        f["id"] == parent for source in loaded["files"] for f in source["shared"]
    ):
        # A shared or joint focus also sits in the trees of the other files that import it.
        importers = _importing_files(
            roots_for(mod_root, vanilla_path, submod_root),
            focus_index,
            loaded["file"],
            _shared_ancestors(parent, loaded["files"]),
        )
        more = load_tree_instances(
            mod_root, focus_index, None, loaded["file"], vanilla_path, submod_root, importers
        )
        trees = _trees_with(parent, more.get("instances", []))
    if not trees:
        return enforce_budget(
            {"ok": False, "parent": parent, "file": loaded["file"], "error": "Focus not in file"}
        )

    # Column offsets from the parent already used in the target row, in any of the trees.
    taken: set[Decimal] = set()
    parent_xy: Optional[tuple[Decimal, Decimal]] = None
    children: dict[str, dict] = {}
    for instance in trees:
        by_id: dict[str, list[dict]] = defaultdict(list)
        for focus in instance["focuses"]:
            by_id[focus["id"]].append(focus)
        positions, _ = resolve_positions(by_id)
        anchor = positions.get(parent)
        if anchor is None:
            return {
                "ok": False,
                "parent": parent,
                "tree": instance["tree"]["id"],
                "error": "Parent position does not resolve; run focus_layout for the chain error",
            }
        parent_xy = parent_xy or (anchor[0], anchor[1])
        for focus in instance["focuses"]:
            position = positions.get(focus["id"])
            if position is None:
                continue
            if position[1] - anchor[1] == below:
                taken.add(position[0] - anchor[0])
            if any(parent in group for group in focus["prerequisites"]):
                children[focus["id"]] = {
                    "id": focus["id"],
                    "x": float(position[0]),
                    "y": float(position[1]),
                }
    assert parent_xy is not None

    px, py = parent_xy
    suggestions = []
    for dx in _columns_outward(SEARCH_WIDTH):
        # x can be fractional, so compare distances as focus_layout does.
        if all(abs(dx - other) >= 2 for other in taken):
            taken.add(Decimal(dx))
            suggestions.append(
                {
                    "x": float(px + dx),
                    "y": float(py + below),
                    "relative_position_id": parent,
                    "relative_x": dx,
                    "relative_y": below,
                }
            )
            if len(suggestions) == count:
                break

    result = {
        "ok": True,
        "parent": parent,
        "file": loaded["file"],
        "trees": [instance["tree"]["id"] for instance in trees],
        "parent_position": {"x": float(px), "y": float(py)},
        "suggestions": suggestions,
        "children_total": len(children),
        "children": sorted(children.values(), key=lambda c: (c["y"], c["x"], c["id"]))[
            :MAX_CHILDREN
        ],
    }
    if len(suggestions) < count:
        result["hint"] = (
            f"Row {float(py + below)} is full within {SEARCH_WIDTH} columns; try below={below + 1}."
        )
    return enforce_budget(result, heavy_keys=("children",))


def _trees_with(parent: str, instances: list[dict]) -> list[dict]:
    return [i for i in instances if any(f["id"] == parent for f in i["focuses"])]


def _shared_ancestors(parent: str, files: list[dict]) -> set[str]:
    """`parent` and every shared focus it requires, directly or through others."""
    requires: dict[str, set[str]] = defaultdict(set)
    for source in files:
        for focus in source["shared"]:
            requires[focus["id"]].update(p for group in focus["prerequisites"] for p in group)
    found, pending = {parent}, [parent]
    while pending:
        for ancestor in requires.get(pending.pop(), set()) - found:
            if ancestor in requires:
                found.add(ancestor)
                pending.append(ancestor)
    return found


def _importing_files(
    roots: list[Path],
    focus_index: Optional[SupportsFocusLookup],
    shared_file: str,
    shared_ids: set[str],
) -> list[str]:
    """Focus files whose trees import one of `shared_ids` by `shared_focus = X`."""
    list_files = getattr(focus_index, "list_files", None)
    if list_files is None:
        return []
    imports = re.compile(
        r"\bshared_focus\s*=\s*(?:" + "|".join(map(re.escape, sorted(shared_ids))) + r")(?![\w.])"
    )
    found = []
    for relpath in list_files():
        if relpath == shared_file:
            continue
        root = resolve_root(roots, relpath)
        text = read_text(root / relpath) if root is not None else None
        if text is not None and imports.search(text):
            found.append(relpath)
    return found


def _columns_outward(width: int):
    """0, 1, -1, 2, -2, ... up to `width` on each side."""
    yield 0
    for step in range(1, width + 1):
        yield step
        yield -step
