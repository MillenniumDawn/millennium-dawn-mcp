"""Focus graph queries — prereq/mutex DAG, cycle detection, reachability.

`focus_graph(tag, ...)` returns the dependency graph for a tag's focus tree.

**Output-size aware.** A major country like ISR or USA has 400+ focuses; the
full-detail response would blow past every MCP client output cap. So the tool
has three detail tiers:

  * `detail="summary"` (default)
      Counts + roots + cycles + dangling_prereqs + external_prereqs only. Fits
      in <5 KB. Use this first to see the shape of the tree.

  * `detail="ids"`
      Adds `nodes: [{id, line, kind}]` and `edges: [{from, to, kind}]` — enough
      to render structure without metadata. Typically 20–80 KB for a big tag.

  * `detail="full"`
      Full per-node metadata (x, y, cost, icon, prereqs, mutex, ai_will_do).
      Always paginate with `node_limit` (default 100) or `focus_ids=[...]` to
      pin a subset.

  * `detail="paths"` (requires `focus_ids=[...]`)
      Per requested focus: an **approximate** completion set (greedy closure,
      not a proven-minimum plan), estimated days (7 days per cost point,
      focus-rush), the chain in completion order, and the focus's `ai_will_do`
      summary. Per-path entries carry `estimate_approximate` and explicit
      cycle, mutex, and unresolved-prerequisite caveats.
      Entries are capped by `node_limit`.

Cycles, dangling prereqs and external prereqs are always computed and returned
because they're small and load-bearing for review. External prereqs are focuses of
another tag, mostly shared ones. They are not nodes of the graph, but cycles and
paths follow them.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator
from pathlib import Path
from typing import Optional, Sequence

from ..indexes import FocusIndex
from ..paradox.schema import extract_focus_records
from ..util.response import enforce_budget, fit_prefix, paginate
from .scope import iter_scope_files

_VALID_DETAIL = ("summary", "ids", "full", "paths")
_SUMMARY_LISTS = ("external_prereqs", "dangling_prereqs", "cycles", "roots")

_DEFAULT_FOCUS_COST = 10.0  # vanilla default when a focus omits `cost`
_DAYS_PER_COST = 7.0
_MAX_EXPANSION_ROUNDS = 256
_MAX_PRUNE_PASSES = 8


def focus_graph(
    tag: str,
    mod_root: Path,
    focus_index: FocusIndex,
    *,
    vanilla_path: Optional[Path] = None,
    submod_root: Optional[Path] = None,
    detail: str = "summary",
    focus_ids: Optional[Sequence[str]] = None,
    node_limit: int = 100,
    edge_limit: int = 500,
    include_edges: bool = True,
    include_nodes: bool = True,
) -> dict:
    """Prerequisite and mutual-exclusion graph of a tag's focuses.

    `detail` sets the size of the answer: `summary` gives counts, roots, cycles and
    prerequisites that are missing or belong to another tag, `ids` and `full` add nodes
    and edges, and `paths` adds prerequisite chains with estimated days for `focus_ids`.
    `node_limit` and `edge_limit` cap the lists. Files that cannot be read or parsed are
    left out of the graph.
    """
    if detail not in _VALID_DETAIL:
        return {
            "ok": False,
            "error": f"Invalid detail '{detail}'. Use one of: {list(_VALID_DETAIL)}",
        }

    tag_upper = tag.upper()
    prefix = tag_upper + "_"
    wanted_ids = {f.upper() for f in focus_ids} if focus_ids else None

    candidate_files = focus_index.files_for_tag(tag)

    def read_focuses(files: Iterable[str]) -> Iterator[dict]:
        # Files that fail to resolve or parse are left out of the graph.
        for parsed in iter_scope_files(files, mod_root, vanilla_path, [], submod_root=submod_root):
            for rec in extract_focus_records(parsed.root, source=parsed.text):
                yield {**rec, "file": parsed.relpath}

    # Always parse fully internally — we need the prereq/mutex links for the
    # graph algorithms regardless of which detail tier the caller asked for.
    full_nodes = [n for n in read_focuses(candidate_files) if n["id"].upper().startswith(prefix)]
    by_id = {n["id"]: n for n in full_nodes}
    external = _external_prerequisites(by_id, focus_index, read_focuses)
    known = {**by_id, **external}

    # Edges + dangling — always computed; cheap relative to the parse.
    all_edges: list[dict] = []
    dangling: list[dict] = []
    external_links: list[dict] = []
    for n in full_nodes:
        for group in n["prerequisites"]:
            for prereq in group:
                all_edges.append({"from": prereq, "to": n["id"], "kind": "prereq"})
                if prereq not in known:
                    dangling.append({"focus": n["id"], "missing": prereq})
                elif prereq in external:
                    place = {key: external[prereq][key] for key in ("file", "line")}
                    external_links.append({"focus": n["id"], "prereq": prereq, **place})
        for m in n["mutually_exclusive"]:
            all_edges.append({"from": m, "to": n["id"], "kind": "mutex"})

    roots = sorted([n["id"] for n in full_nodes if not n["prerequisites"]])

    prereq_succ: dict[str, list[str]] = {fid: [] for fid in known}
    for n in (*full_nodes, *external.values()):
        for prereq in _prerequisite_ids(n):
            if prereq in prereq_succ:
                prereq_succ[prereq].append(n["id"])
    cycles = _find_cycles(prereq_succ)

    # Subset to focus_ids if requested. Done before truncation so the caller's
    # pin always survives.
    if wanted_ids is not None:
        visible_nodes = [n for n in full_nodes if n["id"].upper() in wanted_ids]
        visible_ids = {n["id"] for n in visible_nodes}
        visible_edges = [e for e in all_edges if e["from"] in visible_ids or e["to"] in visible_ids]
    else:
        visible_nodes = full_nodes
        visible_edges = all_edges

    result: dict = {
        "ok": True,
        "tag": tag_upper,
        "detail": detail,
        "node_count": len(full_nodes),
        "edge_count": len(all_edges),
        "roots": roots,
        "cycles": cycles,
        "dangling_prereqs": dangling,
        "external_prereqs": external_links,
    }

    if detail == "paths":
        if not focus_ids:
            return {"ok": False, "error": "detail='paths' requires focus_ids=[...]"}
        cycle_ids = {fid for cyc in cycles for fid in cyc}
        requested, paths_truncated, paths_total = paginate(focus_ids, 0, node_limit)
        by_upper = {fid.upper(): fid for fid in known}
        result["paths"] = [
            _path_entry(req, by_upper.get(req.upper()), known, cycle_ids) for req in requested
        ]
        result["paths_total"] = paths_total
        result["paths_returned"] = len(requested)
        result["paths_truncated"] = paths_truncated
        result["note"] = (
            "estimated_days = 7 days per cost point, uninterrupted focus rush, "
            "approximate greedy completion set: cheapest known member per OR "
            "prerequisite group, not a proven-optimal plan (see path caveats). "
            f"Focuses without an explicit cost count as {_DEFAULT_FOCUS_COST:g}."
        )
        return enforce_budget(result, heavy_keys=("paths", *_SUMMARY_LISTS))

    if detail == "summary":
        # Sample a few node IDs so the agent has something concrete to query next.
        result["sample_node_ids"] = [n["id"] for n in visible_nodes[:20]]
        result["hint"] = (
            "Default detail is 'summary'. Pass detail='ids' for the full id/edge "
            "graph, detail='full' with focus_ids=[...] for metadata on a subset, "
            "or detail='paths' with focus_ids=[...] for prereq chains + timing."
        )
        return enforce_budget(result, heavy_keys=_SUMMARY_LISTS)

    # Pagination for ids/full tiers.
    nodes_total = len(visible_nodes)
    edges_total = len(visible_edges)
    nodes_slice = visible_nodes[: max(node_limit, 0)] if include_nodes else []
    edges_slice = visible_edges[: max(edge_limit, 0)] if include_edges else []

    if detail == "ids":
        result["nodes"] = [
            {"id": n["id"], "line": n["line"], "kind": n["kind"], "file": n["file"]}
            for n in nodes_slice
        ]
    else:  # full
        result["nodes"] = nodes_slice

    # Fit nodes first, then spend any remaining space on edges.
    result["nodes_returned"] = len(nodes_slice)
    result["nodes_truncated"] = include_nodes and nodes_total > len(nodes_slice)
    result.update(edges=[], edges_returned=0, edges_truncated=include_edges and edges_total > 0)
    result = _fit_list(result, "nodes")
    result.update(
        edges=edges_slice,
        edges_returned=len(edges_slice),
        edges_truncated=include_edges and edges_total > len(edges_slice),
    )
    result = _fit_list(result, "edges")
    return enforce_budget(result, heavy_keys=("edges", "nodes", *_SUMMARY_LISTS))


def _prerequisite_ids(node: dict) -> list[str]:
    return [prereq for group in node["prerequisites"] for prereq in group]


def _external_prerequisites(
    by_id: dict[str, dict],
    focus_index: FocusIndex,
    read_focuses: Callable[[Iterable[str]], Iterator[dict]],
) -> dict[str, dict]:
    """Records of the other tags' focuses that those in `by_id` need, directly or indirectly."""
    found: dict[str, dict] = {}
    new: Collection[dict] = by_id.values()
    while new:
        wanted = {p for node in new for p in _prerequisite_ids(node)} - by_id.keys() - found.keys()
        files = {fid: hit["file"] for fid in wanted if (hit := focus_index.resolve(fid))}
        focuses = read_focuses(sorted(set(files.values())))
        new = [node for node in focuses if files.get(node["id"]) == node["file"]]
        found |= {node["id"]: node for node in new}
    return found


def _fit_list(result: dict, key: str) -> dict:
    """Keep the longest prefix of `result[key]` that fits the budget, with counters to match."""
    items = result[key]
    truncated_key = f"{key}_truncated"

    def build(n: int) -> dict:
        return {
            **result,
            key: items[:n],
            f"{key}_returned": n,
            truncated_key: result[truncated_key] or n < len(items),
        }

    return fit_prefix(result, len(items), build)


def _read_cost(c) -> tuple[float, bool]:
    """Return (numeric cost, defaulted). defaulted is True when c is missing or not numeric."""
    try:
        return float(c), False
    except TypeError, ValueError:
        return _DEFAULT_FOCUS_COST, True


def _path_entry(
    requested: str, real: Optional[str], by_id: dict[str, dict], cycle_ids: set
) -> dict:
    """Resolve one focus's approximate completion set and timing estimate.

    The set is greedy: each OR group takes the member with the cheapest
    standalone closure. It does not fully optimize shared ancestors or prove
    mutex feasibility. The result is an approximation, **not** a
    proven-minimum-cost plan; every found entry sets
    `estimate_approximate: True`. What the heuristic could not resolve is
    reported distinctly rather than folded into the estimate:

    * `estimate_unreliable` (str) — set when the closure contains a
      prerequisite cycle, or the expansion/prune budget stopped early.
    * `mutex_conflicts` — mutually exclusive focuses that still co-occur in the
      chosen set (an alternative member that avoids the overlap is preferred
      when one exists; unresolved overlaps are caveats, not dropped members).
    * `unresolved_prereq_groups` — groups whose every member is a dangling id,
      dropped from the plan because nothing in them can complete.
    * `dangling_prereqs` — prerequisite ids not found in any focus file.
    """
    if real is None:
        return {"focus": requested, "found": False}

    chosen, unresolved, expanded = _expand_prerequisites(real, by_id)
    pruned = _prune_unneeded(chosen, real, by_id)

    chain = _completion_order(chosen, by_id)
    entry: dict = {
        "focus": real,
        "found": True,
        # Bounded greedy closure + prune — approximate by construction.
        "estimate_approximate": True,
        "estimated_focus_count": len(chosen),
        "estimated_days": round(sum(_cost_of(f, by_id) for f in chosen) * _DAYS_PER_COST, 1),
        "chain": chain[:100],
        "chain_truncated": len(chain) > 100,
        "ai_will_do": by_id[real].get("ai_will_do"),
    }
    reliability = []
    if chosen & cycle_ids:
        reliability.append("prerequisite cycle in closure; see top-level cycles")
    if not expanded:
        reliability.append("expansion budget stopped early; closure may be incomplete")
    if not pruned:
        reliability.append("pruning budget stopped early; estimate may be larger than needed")
    if reliability:
        entry["estimate_unreliable"] = "; ".join(reliability)
    if mutex_conflicts := _mutex_conflicts(chosen, by_id):
        entry["mutex_conflicts"] = mutex_conflicts
    # Pruning may have dropped the focus that owns an unresolved group.
    if unresolved := [group for group in unresolved if group["focus"] in chosen]:
        entry["unresolved_prereq_groups"] = unresolved
    prereqs = {m for f in chosen for group in by_id[f]["prerequisites"] for m in group}
    if dangling := prereqs - by_id.keys():
        entry["dangling_prereqs"] = sorted(dangling)
    if defaulted := sum(1 for f in chosen if _read_cost(by_id[f].get("cost"))[1]):
        entry["cost_defaulted_count"] = defaulted
    return entry


def _cost_of(fid: str, by_id: dict[str, dict]) -> float:
    return _read_cost(by_id[fid].get("cost"))[0]


def _cheapest_closure(
    fid: str,
    by_id: dict[str, dict],
    cache: dict[str, tuple[frozenset, float]],
    visiting: frozenset = frozenset(),
) -> tuple[frozenset, float]:
    """`fid` plus the cheapest member closure of each OR group, and what they all cost."""
    if fid in cache:
        return cache[fid]
    if fid in visiting:
        # Cycle: count self only; the entry is flagged unreliable.
        return frozenset({fid}), _cost_of(fid, by_id)
    closure = {fid}
    for group in by_id[fid]["prerequisites"]:
        if closure.intersection(group):
            continue
        options = [
            _cheapest_closure(m, by_id, cache, visiting | {fid}) for m in group if m in by_id
        ]
        if options:
            # min keeps the first-declared member on a cost tie.
            closure |= min(options, key=lambda option: option[1])[0]
    cache[fid] = frozenset(closure), sum(_cost_of(item, by_id) for item in closure)
    return cache[fid]


def _closure_clashes(closure: frozenset, chosen: set, by_id: dict[str, dict]) -> bool:
    """True if adding `closure` would put two mutually exclusive focuses in the plan."""
    return any(
        a != b and (b in closure or b in chosen)
        for a in closure
        for b in by_id[a]["mutually_exclusive"]
    ) or any(b in closure for a in chosen for b in by_id[a]["mutually_exclusive"])


def _expand_prerequisites(real: str, by_id: dict[str, dict]) -> tuple[set[str], list[dict], bool]:
    """Add closures to `{real}` until every prerequisite group is met.

    Returns the chosen focuses, the groups with no known member, and whether it
    finished within the round budget.
    """
    chosen = {real}
    unresolved: list[dict] = []
    decided: set[tuple[str, int]] = set()  # (focus id, group index) already handled
    closures: dict[str, tuple[frozenset, float]] = {}
    rounds = 0
    while pending := [
        (owner, index, group)
        for owner in sorted(chosen)
        for index, group in enumerate(by_id[owner]["prerequisites"])
        if (owner, index) not in decided and chosen.isdisjoint(group)
    ]:
        if rounds == _MAX_EXPANSION_ROUNDS:
            return chosen, unresolved, False
        rounds += 1
        for owner, index, group in pending:
            if not chosen.isdisjoint(group):
                continue  # satisfied by an earlier addition this round
            decided.add((owner, index))
            known = [m for m in group if m in by_id]
            if not known:
                unresolved.append({"focus": owner, "group": sorted(set(group))})
                continue
            # Cheapest standalone closure first, then widest coverage of the round's
            # pending groups (shared ancestors), then id, for deterministic ties. The
            # id is unique, so the sort never compares the closures themselves.
            scored: list[tuple[float, int, str, frozenset]] = []
            for m in known:
                closure, cost = _cheapest_closure(m, by_id, closures)
                covers = sum(1 for *_, other in pending if not closure.isdisjoint(other))
                scored.append((cost, -covers, m, closure))
            ranked = [closure for *_, closure in sorted(scored)]
            # When every candidate clashes with the plan, keep the best-ranked one and
            # let the final mutex scan report it.
            chosen |= next((c for c in ranked if not _closure_clashes(c, chosen, by_id)), ranked[0])
    return chosen, unresolved, True


def _prune_unneeded(chosen: set[str], real: str, by_id: dict[str, dict]) -> bool:
    """Drop from `chosen`, costliest first, every focus but `real` that no other one needs.

    Returns whether it finished within the pass budget.
    """
    for _ in range(_MAX_PRUNE_PASSES):
        before = len(chosen)
        for candidate in sorted(chosen - {real}, key=lambda f: (-_cost_of(f, by_id), f)):
            if not _needed_solely(candidate, chosen, by_id):
                chosen.discard(candidate)
        if len(chosen) == before:
            return True
    return False


def _needed_solely(candidate: str, chosen: set[str], by_id: dict[str, dict]) -> bool:
    """True if `candidate` is the only chosen member of another focus's prerequisite group."""
    return any(
        chosen.intersection(group) == {candidate}
        for owner in chosen
        if owner != candidate
        for group in by_id[owner]["prerequisites"]
    )


def _mutex_conflicts(chosen: set[str], by_id: dict[str, dict]) -> list[dict]:
    pairs = {
        (min(a, b), max(a, b))
        for a in chosen
        for b in by_id[a]["mutually_exclusive"]
        if b in chosen and a != b
    }
    return [{"focus": lo, "mutually_exclusive_with": hi} for lo, hi in sorted(pairs)]


def _completion_order(chosen: Collection[str], by_id: dict[str, dict]) -> list[str]:
    """`chosen` by prerequisite depth within the set, ties by id."""
    depth: dict[str, int] = {}

    def depth_of(fid: str, visiting: frozenset) -> int:
        if fid in depth:
            return depth[fid]
        if fid in visiting:
            return 0
        parents = [
            m for group in by_id[fid]["prerequisites"] for m in group if m in chosen and m != fid
        ]
        depth[fid] = 1 + max((depth_of(p, visiting | {fid}) for p in parents), default=-1)
        return depth[fid]

    # In a cycle, depth depends on which focus is visited first.
    return sorted(sorted(chosen), key=lambda f: depth_of(f, frozenset()))


def _find_cycles(graph: dict[str, list[str]]) -> list[list[str]]:
    """Tarjan-style cycle enumeration over a small DAG. Returns one cycle per SCC."""
    cycles: list[list[str]] = []
    color: dict[str, int] = {n: 0 for n in graph}
    stack: list[str] = []

    def dfs(node: str) -> None:
        color[node] = 1
        stack.append(node)
        for nxt in graph.get(node, []):
            if color.get(nxt) == 1:
                cycles.append([*stack[stack.index(nxt) :], nxt])
            elif color.get(nxt) == 0:
                dfs(nxt)
        color[node] = 2
        stack.pop()

    for n in list(graph.keys()):
        if color[n] == 0:
            dfs(n)
    return cycles
