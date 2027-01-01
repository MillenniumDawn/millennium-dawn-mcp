"""Child process that loads the mod's analysis scripts and prints one JSON result.

`main` takes the operation, the mod root and a JSON payload as arguments. Upstream
prints are discarded, so stdout holds only the result.
"""

from __future__ import annotations

import codecs
import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
from collections import Counter, UserDict
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Could not load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class _Refused(Exception):
    """An expected failure. `unsupported`: this checkout lacks the upstream script or its API."""

    def __init__(self, error: str, *, unsupported: bool = False) -> None:
        super().__init__(error)
        self.unsupported = unsupported

    def answer(self, **fields: Any) -> dict:
        """The `ok: false` result for this failure, with `fields` ahead of the error."""
        flag = {"unsupported": True} if self.unsupported else {}
        return {"ok": False, **flag, **fields, "error": str(self)}


def _load_helper(script: Path, label: str, api: tuple[str, ...]) -> Any:
    """Load an upstream script and check that it has every function we call."""
    if not script.is_file():
        raise _Refused(
            f"This Millennium-Dawn checkout has no {label} helper ({script}).", unsupported=True
        )
    # Imports would otherwise leave __pycache__ files in the review-only mod checkout.
    sys.dont_write_bytecode = True
    try:
        module = _load_module(script, f"_md_mcp_upstream_{script.stem}")
    except Exception as exc:
        raise _Refused(f"Could not load upstream {label} APIs: {exc}", unsupported=True) from exc
    missing = [name for name in api if not callable(getattr(module, name, None))]
    if missing:
        raise _Refused(f"Upstream {label} API is missing: {', '.join(missing)}", unsupported=True)
    return module


def _fit_page(build: Callable[[int], dict], limit: int) -> dict:
    """`build(limit)`, or the page for the largest smaller limit that fits one response."""
    result = build(limit)
    # The answer goes out twice, once with escaped quotes: three times this length at most.
    # The import takes half a second, so skip it for a page that fits in any case.
    if len(json.dumps(result)) < 30_000:
        return result
    from md_mcp.util.response import fit_prefix

    return fit_prefix(result, limit, lambda size: {**build(size), "size_truncated": True})


_TICK_LISTS = ("hooks", "events", "decisions")
_TICK_ROW_FIELDS = (
    "name",
    "timer_field",
    "timer_value",
    "bucket",
    "recurring",
    "file",
    "line",
)


def _tick_tag_ok(scope: Any, tag: Any) -> bool:
    # Mirrors render_list's tag_ok: the focused tag always retains global hooks.
    return tag is None or scope in (tag, "GLOBAL")


def _tick_cadence_ok(cadence: Any, cadence_filter: Any) -> bool:
    return cadence_filter is None or cadence == cadence_filter


def _tick_list_rows(report: dict, mode: str, cadence_filter: Any, tag: Any) -> list[dict]:
    """Structured rows shaped like render_list's sections, from the report it reads."""
    rows: list[dict] = []
    if mode == "hooks":
        for hook in sorted(
            report["hooks"], key=lambda item: (-item["work_units"], item["cadence"], item["scope"])
        ):
            if not _tick_cadence_ok(hook["cadence"], cadence_filter):
                continue
            if not _tick_tag_ok(hook["scope"], tag):
                continue
            rows.append(
                {
                    "file": hook["file"],
                    "line": hook["line"],
                    "cadence": hook["cadence"],
                    "scope": hook["scope"],
                }
            )
    elif mode == "events":
        for event_id, record in sorted(report["event_fires"].items()):
            fired_by = [
                fire
                for fire in record["fired_by"]
                if _tick_cadence_ok(fire["cadence"], cadence_filter)
                and _tick_tag_ok(fire["scope"], tag)
            ]
            if not fired_by:
                continue
            rows.append(
                {
                    "id": event_id,
                    "cadences": sorted({fire["cadence"] for fire in fired_by}),
                    "scopes": sorted({fire["scope"] for fire in fired_by}),
                    "def_location": record["def"],
                }
            )
    else:  # decisions
        for decision in sorted(
            report["timed_decisions"], key=lambda item: (item["bucket"], item["name"])
        ):
            if not _tick_cadence_ok(decision["bucket"], cadence_filter):
                continue
            rows.append({field: decision[field] for field in _TICK_ROW_FIELDS})
    return rows


def _tick_tree_stats(tree: dict) -> tuple[int, bool]:
    """Count call-tree nodes and whether any subtree hit the upstream node budget."""
    count = 0
    truncated = False
    stack = [tree]
    while stack:
        node = stack.pop()
        count += 1
        if node.get("truncated"):
            truncated = True
        children = node.get("children")
        if isinstance(children, list):
            stack.extend(children)
    return count, truncated


def _prune_tick_tree(node: dict, limit: int) -> tuple[dict, int, bool]:
    """Keep the first `limit` nodes. Upstream's node budget resets per hook."""
    kept = 0
    dropped = False

    def take(item: dict) -> dict | None:
        nonlocal kept, dropped
        if kept >= limit:
            dropped = True
            return None
        kept += 1
        copied = dict(item)
        children = item.get("children")
        if not isinstance(children, list):
            return copied
        kept_children = []
        for child in children:
            pruned = take(child)
            if pruned is None:
                break
            kept_children.append(pruned)
        if len(kept_children) != len(children):
            dropped = True
            copied["truncated"] = True
        copied["children"] = kept_children
        return copied

    pruned = take(node)
    if pruned is None:
        return (
            {
                "name": node.get("name"),
                "kind": node.get("kind"),
                "children": [],
                "truncated": True,
            },
            0,
            True,
        )
    return pruned, kept, dropped


def _attach_tick_tree(
    module: Any, result: dict, payload: dict, node_limit: int, mod_root: Path
) -> dict:
    cache = payload.get("flamegraph_cache")
    if not payload.get("tree") and not cache:
        return result
    # The HTML uses the CLI's full per-hook budget, not the MCP response limit.
    built = module.build_call_tree(
        module.index_scripted_effects(),
        module.index_events(),
        module.index_effect_locations(),
        **({} if cache else {"max_nodes": node_limit}),
    )
    if cache:
        renders = Path(cache).resolve() / "renders"
        output = renders / "tick_audit.html"
        if renders.is_symlink() or output.is_symlink():
            return {"ok": False, "error": "Refusing a symlink in the flamegraph output path"}
        renders.mkdir(parents=True, exist_ok=True)
        module.write_flamegraph(built, str(output), str(mod_root))
        result.update(flamegraph_path=str(output), total_ops=built["total"])
    if not payload.get("tree"):
        return result

    def with_tree(size: int) -> dict:
        tree, node_count, pruned_away = _prune_tick_tree(built, size)
        _, flagged = _tick_tree_stats(tree)
        return {
            **result,
            "tree": tree,
            "node_limit": size,
            "node_count": node_count,
            "tree_truncated": pruned_away or flagged,
        }

    return _fit_page(with_tree, node_limit)


def _tick_audit(mod_root: Path, payload: dict) -> dict:
    script = mod_root / "tools" / "analysis" / "tick_audit.py"
    list_mode = payload.get("list")
    if list_mode is not None and not (isinstance(list_mode, str) and list_mode in _TICK_LISTS):
        return {"ok": False, "error": f"list must be one of: {', '.join(_TICK_LISTS)}"}
    tree_requested = payload.get("tree", False)
    if not isinstance(tree_requested, bool):
        return {"ok": False, "error": "tree must be a boolean"}
    try:
        node_limit = max(1, int(payload.get("node_limit", 100)))
        limit = max(0, int(payload.get("limit", 20)))
        offset = max(0, int(payload.get("offset", 0)))
    except (TypeError, ValueError, OverflowError) as exc:
        return {"ok": False, "error": f"Invalid pagination values: {exc}"}
    module = _load_module(script, "_md_mcp_upstream_tick_audit")
    cadence_filter = payload.get("cadence")
    if cadence_filter is not None and cadence_filter not in module.CADENCES:
        return {
            "ok": False,
            "error": f"cadence must be one of: {', '.join(module.CADENCES)}",
        }
    tag = payload.get("tag")
    report = module.build_report(tag_filter=tag)
    hooks = report.get("focus_hooks", []) if tag else report.get("hooks", [])
    if cadence_filter is not None:
        hooks = [hook for hook in hooks if hook.get("cadence") == cadence_filter]
    total = len(hooks)
    selected = hooks[offset : offset + limit]
    if list_mode is not None:
        rows = _tick_list_rows(report, list_mode, cadence_filter, tag)
        result = {
            "ok": True,
            "tag": tag,
            "list": list_mode,
            "cadence": cadence_filter,
            "totals": report["totals"],
            "total": len(rows),
            "returned": len(rows[offset : offset + limit]),
            "truncated": offset + limit < len(rows),
            "rows": rows[offset : offset + limit],
        }
        return _attach_tick_tree(module, result, payload, node_limit, mod_root)
    cadence_items = report["cadences"].items()
    if cadence_filter is not None:
        cadence_items = (
            ((cadence_filter, report["cadences"][cadence_filter]),)
            if cadence_filter in report["cadences"]
            else ()
        )
    cadence_summary = {}
    for cadence, data in cadence_items:
        cadence_summary[cadence] = {
            "global_hooks": data["global_hooks"],
            "per_country_hooks": data["per_country_hooks"],
            "countries_with_own_hook": len(data["countries_with_own_hook"]),
            "global_work_units": data["global_work_units"],
            "events_direct": len(data["events_direct"]),
            "events_random_pool": len(data["events_random_pool"]),
            "timed_decisions": len(data["timed_decisions"]),
            "event_loops": len(data["event_loops"]),
        }
    result = {
        "ok": True,
        "tag": tag,
        "totals": report["totals"],
        "cadences": cadence_summary,
        "timed_decisions": len(report["timed_decisions"]),
        "event_loops": len(report["event_loops"]),
        "event_fires": len(report["event_fires"]),
        "total": total,
        "returned": len(selected),
        "truncated": offset + limit < total,
        "hooks": [
            {
                "cadence": hook["cadence"],
                "scope": hook["scope"],
                "file": hook["file"],
                "line": hook["line"],
                "work_units": hook["work_units"],
                "direct_effect_calls": len(hook["direct_effect_calls"]),
                "reached_effects": len(hook["reached_effects"]),
                "events_direct": len(hook["events_direct"]),
                "events_random": len(hook["events_random"]),
            }
            for hook in selected
        ],
    }
    if cadence_filter is not None:
        result["cadence"] = cadence_filter
    return _attach_tick_tree(module, result, payload, node_limit, mod_root)


def _tick_spot_check(mod_root: Path, payload: dict) -> dict:
    script = mod_root / "tools" / "analysis" / "tick_audit.py"
    try:
        module = _load_module(script, "_md_mcp_upstream_tick_audit")
    except Exception as exc:
        return {"ok": False, "error": f"Could not load upstream tick spot-check API: {exc}"}
    scanner = getattr(module, "scan_spot_checks", None)
    if scanner is None:
        return {
            "ok": False,
            "unsupported": True,
            "error": (
                "This Millennium-Dawn checkout does not support tick spot checks "
                "(scan_spot_checks is unavailable)."
            ),
        }
    files = payload.get("files")
    if not isinstance(files, list) or not files or not all(isinstance(path, str) for path in files):
        return {"ok": False, "error": "files must be a non-empty list of changed file paths"}
    try:
        limit = max(0, int(payload.get("limit", 100)))
        offset = max(0, int(payload.get("offset", 0)))
    except (TypeError, ValueError, OverflowError) as exc:
        return {"ok": False, "error": f"Invalid pagination values: {exc}"}
    scan_root_value = payload.get("scan_root")
    roots = [Path(scan_root_value), mod_root] if isinstance(scan_root_value, str) else [mod_root]
    scan_files, invalid = _validated_spot_files(roots, files)
    if invalid:
        return {
            "ok": False,
            "error": "tick spot checks accept only existing regular .txt files inside the mod root",
            "invalid_files": invalid[:20],
        }
    # The upstream helpers resolve and label every file against their module
    # level root. Build a temporary view containing only the selected files so
    # overlay files shadow base files and base-only paths remain available to
    # the same cross-file scan (for example, scripted effect references).
    original_root = getattr(module, "REPO_ROOT", None)
    try:
        with tempfile.TemporaryDirectory(prefix="md-mcp-tick-spot-") as temp_root:
            selected_root = Path(temp_root)
            safe_files = []
            for scan_root, relpaths in scan_files.items():
                for relpath in relpaths:
                    destination = selected_root / relpath
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes((scan_root / relpath).read_bytes())
                    safe_files.append(relpath)
            if original_root is not None:
                module.__dict__["REPO_ROOT"] = str(selected_root)
            report = scanner(sorted(safe_files), scope=payload.get("scope"))
    finally:
        if original_root is not None:
            module.__dict__["REPO_ROOT"] = original_root
    findings = report.get("findings", [])
    diagnostics = report.get("diagnostics", [])
    total_findings = len(findings)
    total_diagnostics = len(diagnostics)
    fatal_diagnostics = sum(
        bool(item.get("fatal")) and not item.get("suppressed") for item in diagnostics
    )
    suppressed_diagnostics = sum(bool(item.get("suppressed")) for item in diagnostics)
    severity_counts: dict[str, int] = {"error": 0, "warning": 0, "info": 0}
    for finding in findings:
        severity = str(finding.get("severity", "medium")).casefold()
        mapped = (
            "error"
            if severity in {"critical", "high", "error"}
            else ("info" if severity in {"low", "info"} else "warning")
        )
        severity_counts[mapped] += 1
    severity_counts["error"] += fatal_diagnostics
    severity_counts["warning"] += max(
        0, total_diagnostics - fatal_diagnostics - suppressed_diagnostics
    )
    return {
        "ok": True,
        "mode": report.get("mode"),
        "filters": report.get("filters"),
        "summary": report.get("summary", {}),
        "assumptions": report.get("assumptions", []),
        "total": total_findings,
        "returned": len(findings[offset : offset + limit]),
        "truncated": offset + limit < total_findings,
        "diagnostics_total": total_diagnostics,
        "diagnostics_returned": len(diagnostics[offset : offset + limit]),
        "diagnostics_truncated": offset + limit < total_diagnostics,
        "diagnostics_summary": {
            "total": total_diagnostics,
            "fatal": fatal_diagnostics,
            "suppressed": suppressed_diagnostics,
            "warning": max(0, total_diagnostics - fatal_diagnostics - suppressed_diagnostics),
        },
        "severity_counts": severity_counts,
        "findings": findings[offset : offset + limit],
        "diagnostics": diagnostics[offset : offset + limit],
    }


def _validated_spot_files(
    roots: list[Path], files: list[str]
) -> tuple[dict[Path, list[str]], list[str]]:
    """Resolve explicit files overlay-first without allowing unsafe shadow fallback."""
    available_roots: list[Path] = []
    for root in roots:
        try:
            resolved_root = root.resolve(strict=True)
        except OSError:
            continue
        if resolved_root.is_dir() and resolved_root not in available_roots:
            available_roots.append(resolved_root)

    safe: dict[Path, list[str]] = {}
    invalid: list[str] = []
    selected_roots: dict[str, tuple[Path, str]] = {}
    for value in files:
        requested = Path(value)
        if not requested.is_absolute() and ".." in requested.parts:
            invalid.append(value)
            continue
        selected: tuple[Path, Path] | None = None
        for root in available_roots:
            candidate = requested if requested.is_absolute() else root / requested
            # An absolute path can only be considered by the root containing
            # it. Relative paths are tested overlay-first; once any overlay
            # entry exists (including a directory or symlink), it shadows the
            # base and must be valid rather than silently falling through.
            try:
                lexical_inside = os.path.commonpath((str(root), str(candidate.absolute()))) == str(
                    root
                )
            except ValueError:
                lexical_inside = False
            if requested.is_absolute() and not lexical_inside:
                continue
            linked = candidate.is_symlink()
            parent = candidate.parent
            while not linked and parent != root and parent != parent.parent:
                linked = parent.is_symlink()
                parent = parent.parent
            present = os.path.lexists(candidate) or linked
            if not present:
                continue
            try:
                resolved = candidate.resolve(strict=True)
                inside = os.path.commonpath((str(root), str(resolved))) == str(root)
            except OSError, ValueError:
                invalid.append(value)
                break
            if inside and not linked and resolved.is_file() and resolved.suffix == ".txt":
                selected = (root, resolved)
                break
            invalid.append(value)
            break
        if selected is None:
            if value not in invalid:
                invalid.append(value)
            continue
        root, resolved = selected
        relpath = resolved.relative_to(root).as_posix()
        previous = selected_roots.get(relpath)
        if previous is not None and previous[0] != root:
            invalid.extend((previous[1], value))
            continue
        selected_roots[relpath] = (root, value)
        safe.setdefault(root, []).append(relpath)
    return {root: sorted(set(paths)) for root, paths in safe.items()}, list(dict.fromkeys(invalid))


def _estimate_gdp(mod_root: Path, payload: dict) -> dict:
    tag = str(payload.get("tag", "")).upper()
    if not re.fullmatch(r"[A-Z0-9]{2,4}", tag):
        return {"ok": False, "error": "tag must be a 2-4 character country tag"}

    script = mod_root / "tools" / "analysis" / "estimate_gdp.py"
    module = _load_module(script, "_md_mcp_upstream_estimate_gdp")
    states_dir = mod_root / "history" / "states"
    module.__dict__.update(
        {
            "BASE_DIR": str(mod_root),
            "STATES_DIR": str(states_dir),
            "COUNTRIES_DIR": str(mod_root / "history" / "countries"),
            "IDEAS_DIR": str(mod_root / "common" / "ideas"),
        }
    )

    idea_db = module.parse_all_ideas()
    states = []
    try:
        filenames = sorted(os.listdir(states_dir))
    except OSError as exc:
        return {"ok": False, "error": f"Could not list state history: {exc}", "tag": tag}
    for filename in filenames:
        if not filename.endswith(".txt"):
            continue
        path = states_dir / filename
        with path.open("r", encoding="utf-8") as state_file:
            content = state_file.read()
        owner = re.search(r"^\s*owner\s*=\s*(\w+)", content, re.MULTILINE)
        if owner and owner.group(1).upper() == tag:
            states.append(module.parse_state_file_from_content(content, filename))

    if not states:
        return {"ok": False, "error": f"No states found for {tag}", "tag": tag}
    result = module.compute_country_gdp(tag, states, idea_db)
    if result is None:
        return {"ok": False, "error": f"GDP calculation returned no result for {tag}", "tag": tag}
    return {
        "ok": True,
        "tag": tag,
        "gdp_total": round(result["gdp_total"], 2),
        "gdp_per_capita": round(result["gdp_per_capita"], 2),
        "population": result["population"],
        "population_m": round(result["population_m"], 2),
        "states": result["num_states"],
        "overall_productivity": round(result["overall_productivity"], 2),
        "breakdown": {
            "buildings": round(result["gdp_from_buildings_scaled"], 2),
            "healthcare": round(result["gdp_from_healthcare"], 2),
            "agriculture": round(result["gdp_from_agriculture_scaled"], 2),
            "resources": round(result["gdp_from_resources_scaled"], 2),
        },
    }


def _event_load(mod_root: Path, payload: dict) -> dict:
    script = mod_root / "tools" / "analysis" / "event_load.py"
    module = _load_module(script, "_md_mcp_upstream_event_load")
    tag = str(payload.get("tag", "USA")).upper()
    if not re.fullmatch(r"[A-Z0-9]{2,4}", tag):
        return {"ok": False, "error": "tag must be a 2-4 character country tag"}
    try:
        window = max(1, int(payload.get("window", 45)))
        threshold = max(0, int(payload.get("threshold", 3)))
        limit = max(0, int(payload.get("limit", 20)))
        offset = max(0, int(payload.get("offset", 0)))
    except (TypeError, ValueError, OverflowError) as exc:
        return {"ok": False, "error": f"Invalid numeric parameter: {exc}"}
    rows = {
        year: deliveries
        for year, deliveries in module.collect(tag, str(mod_root)).items()
        if deliveries
    }

    def page(size: int) -> dict:
        years = []
        flagged = []
        for year in sorted(rows):
            deliveries = sorted(rows[year], key=lambda item: item[1])
            days = [day for _, day in deliveries]
            peak = module.busiest(days, window)
            events = deliveries[offset : offset + size]
            entry = {
                "year": year,
                "total": len(deliveries),
                "busiest_window": peak,
                "flagged": peak >= threshold,
                "events_total": len(deliveries),
                "events_returned": len(events),
                "events_truncated": offset + size < len(deliveries),
                "events": [{"id": event, "day_offset": day} for event, day in events],
            }
            years.append(entry)
            if peak >= threshold:
                # The year's events are in `years`; repeating them here doubled the answer.
                flagged.append({"year": year, "busiest_window": peak})
        return {
            "ok": True,
            "tag": tag,
            "window": window,
            "threshold": threshold,
            "total": len(years),
            "returned": len(years),
            "truncated": any(year["events_truncated"] for year in years),
            "years": years,
            "flagged_years": flagged,
        }

    return _fit_page(page, limit)


def _game_log_summary(mod_root: Path, payload: dict) -> dict:
    from md_mcp.util.pathing import PathAccessError, resolve_run_output

    uploads = payload.get("uploads_dir")
    try:
        log_path = resolve_run_output(
            payload.get("path", ""), mod_root, Path(uploads) if uploads else None
        )
    except PathAccessError as exc:
        return {"ok": False, "error": str(exc)}
    try:
        top = max(0, int(payload.get("top", 15)))
        limit = max(0, int(payload.get("limit", 100)))
        offset = max(0, int(payload.get("offset", 0)))
        countries = payload.get("countries") or []
        if not isinstance(countries, list) or any(not isinstance(item, str) for item in countries):
            return {"ok": False, "error": "countries must be a list of country names"}
        since = payload.get("since")
        until = payload.get("until")
    except (TypeError, ValueError, OverflowError) as exc:
        return {"ok": False, "error": f"Invalid numeric parameter: {exc}"}
    script = mod_root / "tools" / "summarize_game_log.py"
    module = _load_module(script, "_md_mcp_upstream_game_log")
    try:
        data = module.parse(
            str(log_path),
            since=module.parse_date_arg(since),
            until=module.parse_date_arg(until),
        )
    except (OSError, ValueError, IndexError) as exc:
        return {"ok": False, "path": str(log_path), "error": str(exc)}
    if data["stats"]["parsed"] == 0:
        return {"ok": False, "path": str(log_path), "error": "No scripted MD log entries found"}
    selected_countries = module.pick_countries(data, countries, 0)
    summary = json.loads(module.to_json(data, countries=selected_countries, top=top))
    paged = []
    for key in ("conflicts", "politics", "annexations"):
        records = summary.get(key, [])
        page = records[offset : offset + limit]
        summary[key] = page
        paged.append((key, len(records), len(page), offset + limit < len(records)))
    for key in ("economy", "inflation", "focus_countries"):
        mapping = summary.get(key, {})
        ordered = sorted(mapping)
        page_keys = ordered[offset : offset + limit]
        summary[key] = {country: mapping[country] for country in page_keys}
        paged.append((key, len(ordered), len(page_keys), offset + limit < len(ordered)))
    summary.update({"ok": True, "path": str(log_path), "offset": offset, "limit": limit})
    for key, total, returned, truncated in paged:
        summary[f"{key}_total"] = total
        summary[f"{key}_returned"] = returned
        summary[f"{key}_truncated"] = truncated
    return summary


def _paginate_tree(value: Any, prefix: str, limit: int, offset: int, metadata: dict) -> Any:
    if isinstance(value, list):
        total = len(value)
        nested = any(_contains_list(item) for item in value)
        page = value if nested else value[offset : offset + limit]
        metadata["lists"] += 1
        # Only a partial page needs an entry: a whole list's length is its total.
        if len(page) < total:
            metadata["partial"][prefix] = {
                "total": total,
                "returned": len(page),
                "truncated": offset + limit < total,
            }
        return [
            _paginate_tree(
                item,
                f"{prefix}[{index if nested else offset + index}]",
                limit,
                offset,
                metadata,
            )
            for index, item in enumerate(page)
        ]
    if isinstance(value, dict):
        return {
            key: _paginate_tree(item, f"{prefix}.{key}" if prefix else key, limit, offset, metadata)
            for key, item in value.items()
        }
    return value


def _contains_list(value: Any) -> bool:
    if isinstance(value, list):
        return True
    if isinstance(value, dict):
        return any(_contains_list(item) for item in value.values())
    return False


def _ai_path_report(mod_root: Path, payload: dict) -> dict:
    tag = str(payload.get("tag", "")).upper()
    if not re.fullmatch(r"[A-Z0-9]{2,4}", tag):
        return {"ok": False, "error": "tag must be a 2-4 character country tag"}
    try:
        limit = max(0, int(payload.get("limit", 15)))
        offset = max(0, int(payload.get("offset", 0)))
    except (TypeError, ValueError, OverflowError) as exc:
        return {"ok": False, "error": f"Invalid pagination values: {exc}"}
    requested = payload.get("section")
    if requested is None:
        sections = list(
            (
                "rule",
                "wiring",
                "owners",
                "matrix",
                "graph",
                "plans",
                "rewards",
                "mechanics",
                "government",
            )
        )
    elif isinstance(requested, str):
        sections = [requested]
    elif isinstance(requested, list) and all(isinstance(item, str) for item in requested):
        sections = requested
    else:
        return {"ok": False, "error": "section must be a string or list of strings"}
    script = mod_root / "tools" / "analysis" / "ai_path_report.py"
    module = _load_module(script, "_md_mcp_upstream_ai_path_report")
    allowed = set(module.SECTIONS) | {"all"}
    if not sections or any(section not in allowed for section in sections):
        return {"ok": False, "error": f"section must be one of: {', '.join(sorted(allowed))}"}
    report = module.build_report(str(mod_root), tag, 0)
    if "all" not in sections:
        selected = set(sections)
        if "wiring" in selected:
            selected.add("rule")
        for name in module.SECTIONS:
            if name not in selected:
                report.pop(name, None)

    def page(size: int) -> dict:
        metadata: dict = {"lists": 0, "partial": {}}
        result = _paginate_tree(report, "", size, offset, metadata)
        result.update({"ok": True, "sections": sections, "pagination": metadata})
        return result

    return _fit_page(page, limit)


def _focus_reward_audit(mod_root: Path, payload: dict) -> dict:
    script = mod_root / "tools" / "analysis" / "focus_reward_audit.py"
    module = _load_module(script, "_md_mcp_upstream_focus_reward_audit")
    tag, section = payload["tag"], payload["section"]
    # The CLI assembles the event choices and granted ideas before calling build_report.
    with contextlib.redirect_stdout(io.StringIO()) as output:
        try:
            module.main(["--root", str(mod_root), "--tag", tag, "--json"])
            report = json.loads(output.getvalue())
        except (SystemExit, json.JSONDecodeError) as exc:
            return {"ok": False, "tag": tag, "error": str(exc)}
    offset, limit = payload["offset"], payload["limit"]
    total = len(report[section])
    rows = report[section][offset : offset + limit]
    if section == "branches":
        for row in rows:
            row["forks"] = len(row["forks"])
            row["stacking"] = len(row["stacking"])
    return {
        "ok": True,
        "tag": tag,
        "section": section,
        "focus_count": len(report["focuses"]),
        "branch_count": len(report["branches"]),
        "ideas_not_found": len(report["ideas_not_found"]),
        "total": total,
        "returned": len(rows),
        "truncated": offset + len(rows) < total,
        "rows": rows,
    }


_OVERLAP_API = (
    "Scenario",
    "build_report",
    "evaluate",
    "iter_focus_blocks",
    "parse_date",
    "parse_focus_file",
    "read_script",
    "resolve_positions",
    "resolve_visibility",
)


def _focus_overlap_scenarios(mod_root: Path, payload: dict) -> dict:
    """Same-cell focuses of one file in one scenario. The tool has checked every argument."""
    try:
        return _overlap_report(mod_root, payload)
    except _Refused as exc:
        return exc.answer(file=payload["file"])
    except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
        return _Refused(f"Focus analysis failed: {exc}").answer(file=payload["file"])


def _overlap_report(mod_root: Path, payload: dict) -> dict:
    date, region = payload["date"], payload["region"]
    module = _load_helper(
        mod_root / "tools" / "analysis" / "focus_overlap_report.py",
        "focus overlap",
        (*_OVERLAP_API, "parse_region") if region else _OVERLAP_API,
    )
    source = Path(payload["file"])
    scenario = module.Scenario(
        tag=payload["tag"],
        completed=frozenset(payload["completed"]),
        date=module.parse_date(date) if date else None,
    )
    expected = _focus_ids(source)
    text = module.read_script(str(source))
    # Helpers that decide has_focus_tree read the tree from the file, as their CLI does.
    file_focus_tree = getattr(module, "file_focus_tree", None)
    if file_focus_tree is not None:
        scenario.focus_tree = file_focus_tree(text)
    focuses = module.parse_focus_file(text)
    if set(focuses) != expected:
        raise _Refused(
            "Upstream helper did not recognize the focus definitions in this file; "
            f"parsed {len(focuses)} of {len(expected)} ids, "
            f"missing={sorted(expected - set(focuses))[:10]}, "
            f"unexpected={sorted(set(focuses) - expected)[:10]}."
        )
    report = module.build_report(
        focuses,
        module.resolve_positions(focuses, scenario),
        module.resolve_visibility(focuses, scenario),
        scenario,
        module.parse_region(region) if region else None,
        payload["adjacent"],
        True,
    )
    diagnostics = _overlap_diagnostics(module, focuses, scenario, text)
    kinds = Counter(item["kind"] for item in diagnostics)
    unknown = kinds["unknown_allow_branch"] + kinds["unknown_offset_trigger"]
    unresolved = kinds["cyclic_relative_chain"] + kinds["missing_relative_target"]

    limit, offset = payload["limit"], payload["offset"]
    positions = _page("positions", report["map"], limit, offset)
    if not payload["include_positions"]:
        positions.update(positions_returned=0, positions_truncated=False, positions=[])
    result = {
        "ok": True,
        "file": str(source),
        "scenario": report["scenario"],
        "evaluation": {
            "kind": "upstream helper approximation",
            "exact_engine_evaluation": False,
            "unknown_offsets_applied": False,
            "unknown_allow_branch_keeps_visibility": True,
        },
        "focus_total": report["focuses"],
        "visible_total": report["visible"],
        **_page("collision_groups", report["collisions"], limit, offset),
        "positions_included": payload["include_positions"],
        **positions,
        **_page("diagnostics", diagnostics, limit, offset),
        "unknown_condition_total": unknown,
        "unresolved_chain_total": unresolved,
        "positions_are_partial": unknown > 0 or unresolved > 0,
    }
    if payload["adjacent"]:
        result["adjacent_included"] = True
        result.update(_page("adjacent_pairs", report["adjacent"], limit, offset))
    return result


def _focus_ids(source: Path) -> set[str]:
    """Focus ids by our own strict parser, to catch any the upstream patterns miss."""
    from md_mcp.paradox import ParseError, parse_string
    from md_mcp.paradox.nodes import SymbolNode
    from md_mcp.paradox.schema import iter_focus_definitions

    try:
        root = parse_string(source.read_text(encoding="utf-8-sig"), error_prefix=f"{source}: ")
    except ParseError as exc:
        raise _Refused(f"Focus file is malformed Paradox script: {exc}") from exc
    ids: set[str] = set()
    for node, _kind in iter_focus_definitions(root):
        id_node = node.get("id")
        value = id_node.value if id_node is not None else None
        if isinstance(value, str):
            raise _Refused(
                "Quoted focus ids are not supported by the upstream overlap helper; "
                "use unquoted focus ids."
            )
        if isinstance(value, SymbolNode):
            ids.add(value.name)
        elif isinstance(value, (int, float)):
            ids.add(str(value))
    return ids


def _overlap_diagnostics(module: Any, focuses: dict, scenario: Any, text: str) -> list[dict]:
    """Repeated ids, conditions upstream cannot decide and broken position chains."""
    definitions = Counter(focus_id for focus_id, *_rest in module.iter_focus_blocks(text))
    diagnostics: list[dict] = [
        {"kind": "duplicate_id", "focus_id": focus_id, "definitions": count}
        for focus_id, count in definitions.items()
        if count > 1
    ]
    for focus_id, focus in focuses.items():
        if focus.allow_branch is not None and module.evaluate(focus.allow_branch, scenario) is None:
            diagnostics.append({"kind": "unknown_allow_branch", "focus_id": focus_id})
        for offset_block in focus.offsets:
            if module.evaluate(offset_block.trigger, scenario) is None:
                diagnostics.append({"kind": "unknown_offset_trigger", "focus_id": focus_id})
        problem = _chain_problem(focuses, focus_id)
        if problem is not None:
            diagnostics.append(problem)
    return diagnostics


def _chain_problem(focuses: dict, focus_id: str) -> dict | None:
    """Why the `relative_position_id` chain of a focus reaches no fixed position, if so."""
    seen: set[str] = set()
    current = focus_id
    while current not in seen:
        seen.add(current)
        parent = focuses[current].relative_to
        if parent is None:
            return None
        if parent not in focuses:
            return {"kind": "missing_relative_target", "focus_id": current, "target": parent}
        current = parent
    return {"kind": "cyclic_relative_chain", "focus_id": focus_id}


def _page(name: str, rows: list, limit: int, offset: int) -> dict:
    """One page of `rows` with its `_total`, `_returned` and `_truncated` counters."""
    page = rows[offset : offset + limit]
    return {
        f"{name}_total": len(rows),
        f"{name}_returned": len(page),
        f"{name}_truncated": offset + limit < len(rows),
        name: page,
    }


RENAME_SCAN_TREES = ("common", "events", "history", "interface")
RENAME_SCAN_SUFFIXES = frozenset({".txt", ".gui", ".gfx", ".mod"})
_WORD_RE = re.compile(r"[A-Za-z0-9_]+")


class _CountingMapping(UserDict[str, str]):
    """Records which occurrences of mapped IDs upstream `_replace_ids` actually changes.

    Only lookups whose value differs from the key count: upstream also stores
    already-canonical IDs in the mapping, and replacing them changes nothing.
    """

    def __init__(self, mapping: dict[str, str]) -> None:
        super().__init__(mapping)
        self.changed = 0

    def __getitem__(self, key: str) -> str:
        value = super().__getitem__(key)
        if value != key:
            self.changed += 1
        return value


class _RenameFile(NamedTuple):
    """A file the rename covers. `kind` is `focus`, `loc` or `script`."""

    path: Path
    root_index: int
    kind: str

    def read(self) -> str:
        # As upstream reads them: a BOM stays in script text. Bytes keep the line endings.
        encoding = "utf-8-sig" if self.kind == "loc" else "utf-8"
        try:
            return self.path.read_bytes().decode(encoding)
        except UnicodeDecodeError as exc:
            raise _Refused(f"{self.path.name} is not valid {encoding} text: {exc}") from exc

    def renamed(self, module: Any, text: str, mapping: Mapping[str, str]) -> str:
        """`text` with upstream's replacements for this kind of file."""
        if self.kind == "loc":
            return module._replace_ids(text, mapping, localization=True)
        return "".join(
            module._replace_ids(line, mapping, focus_file=self.kind == "focus")
            for line in text.splitlines(keepends=True)
        )


def _rename_focus_ids(mod_root: Path, payload: dict) -> dict:
    """Plan upstream's focus ID rename, or preview one file. The tool has checked the arguments.

    Only the helpers that work on text are used: upstream's `rename_focus_ids` writes files.
    """
    try:
        return _rename_result(mod_root, payload)
    except _Refused as exc:
        return exc.answer()


def _rename_result(mod_root: Path, payload: dict) -> dict:
    module = _load_helper(
        mod_root / "tools" / "standardization" / "rename_focus_ids.py",
        "focus ID rename",
        ("extract_focus_ids", "_replace_ids"),
    )
    roots = [Path(root).resolve() for root in payload["allowed_roots"]]
    sources = _rename_sources(roots, payload)
    focus = next(file for file in sources.values() if file.kind == "focus")
    try:
        mapping = module.extract_focus_ids(focus.read(), payload["tag"])
    except ValueError as exc:
        raise _Refused(str(exc)) from exc
    if not mapping:
        raise _Refused(f"No focus IDs found in {focus.path.name}")
    files = {**_rename_scan(roots), **sources}
    if payload["path"] is not None:
        return _rename_preview(module, files, mapping, payload)
    return _rename_plan(module, files, mapping, payload)


def _rename_sources(roots: list[Path], payload: dict) -> dict[str, _RenameFile]:
    """The focus file and the optional localisation file of the call, by relative path."""
    sources: dict[str, _RenameFile] = {}
    for kind in ("focus", "loc"):
        field = f"{kind}_file"
        if payload[field] is None:
            continue
        path = Path(payload[field])
        index = next(index for index, root in enumerate(roots) if path.is_relative_to(root))
        rel = path.relative_to(roots[index]).as_posix()
        # Do not rename a base definition hidden by the overlay.
        if any(os.path.lexists(root / rel) for root in roots[:index]):
            raise _Refused(
                f"{field} {path} is shadowed at {rel} by a higher-priority content "
                "root; select the shadowing overlay copy explicitly so the plan "
                "cannot leave dangling references"
            )
        sources[rel] = _RenameFile(path, index, kind)
    return sources


def _rename_scan(roots: list[Path]) -> dict[str, _RenameFile]:
    """Script files of the scan trees by relative path; a file in an earlier root hides later ones.

    rglob and is_file follow links, so every path is resolved before it is accepted.
    """
    files: dict[str, _RenameFile] = {}
    for index, root in enumerate(roots):
        for tree in RENAME_SCAN_TREES:
            base = root / tree
            if not base.is_dir():
                continue
            if not base.resolve().is_relative_to(root):
                raise _Refused(
                    f"{tree}/ links outside the mod scan roots; the rename plan refuses to read it"
                )
            for candidate in base.rglob("*"):
                if candidate.suffix not in RENAME_SCAN_SUFFIXES:
                    continue
                path = candidate.resolve()
                if not path.is_relative_to(root):
                    raise _Refused(
                        f"{candidate.relative_to(root).as_posix()} links outside the mod "
                        "scan roots; the rename plan refuses to read it"
                    )
                if not path.is_file():
                    continue
                rel = path.relative_to(root).as_posix()
                if (
                    rel.split("/", 1)[0] not in RENAME_SCAN_TREES
                    or path.suffix not in RENAME_SCAN_SUFFIXES
                ):
                    raise _Refused(
                        f"{candidate.relative_to(root).as_posix()} resolves to {rel}, which "
                        "is not a .txt/.gui/.gfx/.mod file under common/, events/, history/, "
                        "or interface/"
                    )
                files.setdefault(rel, _RenameFile(path, index, "script"))
    return files


def _rename_preview(
    module: Any, files: dict[str, _RenameFile], mapping: dict[str, str], payload: dict
) -> dict:
    """The new text of `path`, which has to be a file the plan covers."""
    rel, file = next(
        ((rel, file) for rel, file in files.items() if str(file.path) == payload["path"]),
        (None, None),
    )
    if file is None:
        raise _Refused(
            "path is not part of the rename plan (it must be the focus or localisation "
            "file, or a .txt/.gui/.gfx/.mod file under common/, events/, history/, or "
            "interface/)"
        )
    text = file.read()
    output = file.renamed(module, text, mapping)
    had_bom = file.path.read_bytes().startswith(codecs.BOM_UTF8)
    notes = []
    if had_bom and file.kind == "loc":
        notes.append("the input has a UTF-8 BOM and the returned txt does not")
    elif had_bom:
        notes.append("the returned txt retains the file's UTF-8 BOM character")
    if file.kind == "loc" and output != text:
        notes.append(
            "upstream writes changed localisation back with a UTF-8 BOM; "
            "write the file back with one"
        )
    preview = {
        "ok": True,
        "tag": payload["tag"],
        "path": rel,
        "root": payload["root_labels"][file.root_index],
        "kind": file.kind,
        "changed": output != text,
        "mapping_count": len(mapping),
        "text": output,
    }
    if had_bom:
        preview["had_bom"] = True
    if notes:
        preview["note"] = "; ".join(notes)
    return preview


def _rename_plan(
    module: Any, files: dict[str, _RenameFile], mapping: dict[str, str], payload: dict
) -> dict:
    """Every file the rename changes, with the number of replacements in each."""
    # Already-canonical IDs map to themselves and change nothing; leave them out.
    renames = [(old, new) for old, new in mapping.items() if old != new]
    words = {word for old, _new in renames for word in _WORD_RE.findall(old)}
    counting = _CountingMapping(mapping)
    changed: list[dict] = []
    # The focus and localisation files are reported by name, changed or not.
    named: dict[str, dict] = {}
    for rel, file in sorted(files.items(), key=lambda item: (item[1].root_index, item[0])):
        counting.changed = 0
        text = file.read()
        # Upstream tries every pattern on every line, and most files name no renamed focus.
        if file.kind == "script" and words.isdisjoint(_WORD_RE.findall(text)):
            continue
        has_changed = file.renamed(module, text, counting) != text
        if file.kind != "script":
            named[file.kind] = {f"{file.kind}_file": rel, f"{file.kind}_changed": has_changed}
        if has_changed:
            root = payload["root_labels"][file.root_index]
            changed.append({"path": rel, "root": root, "replacements": counting.changed})
    limit, offset = payload["limit"], payload["offset"]
    page = changed[offset : offset + limit]
    mapping_page = dict(renames[offset : offset + limit])
    return {
        "ok": True,
        "tag": payload["tag"],
        **named["focus"],
        "mapping": mapping_page,
        "mapping_count": len(mapping),
        "mapping_total": len(renames),
        "mapping_returned": len(mapping_page),
        "mapping_truncated": offset + limit < len(renames),
        "changed_total": len(changed),
        "limit": limit,
        "offset": offset,
        "total": len(changed),
        "returned": len(page),
        "truncated": offset + limit < len(changed),
        "files": page,
        **named.get("loc", {}),
    }


def run(operation: str, mod_root: Path, payload: dict) -> dict:
    """Dispatch one operation. Expected failures come back as `ok: false`."""
    if operation == "tick_audit":
        return _tick_audit(mod_root, payload)
    if operation == "rename_focus_ids":
        return _rename_focus_ids(mod_root, payload)
    if operation == "tick_spot_check":
        return _tick_spot_check(mod_root, payload)
    if operation == "estimate_gdp":
        return _estimate_gdp(mod_root, payload)
    if operation == "event_load":
        return _event_load(mod_root, payload)
    if operation == "game_log_summary":
        return _game_log_summary(mod_root, payload)
    if operation == "run_output":
        from md_mcp.analysis.run_output import read_run_output

        try:
            return read_run_output(mod_root, **payload)
        except (OSError, ValueError, ImportError) as exc:
            return {"ok": False, "error": str(exc)[:1000]}
    if operation == "ai_path_report":
        return _ai_path_report(mod_root, payload)
    if operation == "focus_reward_audit":
        return _focus_reward_audit(mod_root, payload)
    if operation == "focus_overlap_scenarios":
        return _focus_overlap_scenarios(mod_root, payload)
    return {"ok": False, "error": f"Unknown operation: {operation}"}


def main() -> int:
    """Run the operation named on the command line on the payload from stdin.

    Prints one JSON result.
    """
    try:
        operation, root = sys.argv[1:3]
        payload = json.load(sys.stdin)
        with contextlib.redirect_stdout(io.StringIO()):
            result = run(operation, Path(root), payload)
    except Exception as exc:
        result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    sys.stdout.write(json.dumps(result, ensure_ascii=False))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
