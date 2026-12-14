"""Read one explicit run output in the isolated upstream analysis shim."""

from __future__ import annotations

import json
import math
import re
from argparse import Namespace
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from ..util.pathing import resolve_run_output
from ..util.response import coerce_int, enforce_budget, fit_prefix
from ..util.upstream_modules import UpstreamModules
from .focus_scenario import check_country

_REPORT = tuple[dict, Iterable]


def _check_section(section: str, *choices: str) -> None:
    if section not in choices:
        raise ValueError(f"section must be one of: {', '.join(choices)}")


def _focus_pacing(module, path, root, *, section, gap_days, max_gaps) -> _REPORT:
    _check_section(section, "countries", "gaps", "completions", "unattributed")
    if gap_days < 0 or max_gaps < 0:
        raise ValueError("gap_days and max_gaps must be nonnegative")
    if not (root / "common/national_focus").is_dir():
        raise ValueError("missing common/national_focus")
    report = module.report(
        Namespace(log=path, mod_root=root, save=[], gap_days=gap_days, max_gaps=max_gaps)
    )
    countries = report["countries"]
    summary = {
        "verdict": report["verdict"],
        "gap_count": report["gap_count"],
        "observed_threshold_exceeded": report["observed_threshold_exceeded"],
        "country_count": len(countries),
        "unattributed_count": len(report["unattributed"]),
    }
    if section == "unattributed":
        return summary, report["unattributed"]
    if section == "countries":
        return summary, (
            {
                "tag": tag,
                "start": data["start"],
                "end": data["end"],
                "completions": len(data["completions"]),
                "gaps": len(data["gaps"]),
            }
            for tag, data in countries.items()
        )
    return summary, (
        {"tag": tag, **row} for tag, data in countries.items() for row in data[section]
    )


def _content_coverage(module, path, root, *, tag, section) -> _REPORT:
    _check_section(section, "never_fired", "fired", "fired_not_found", "namespaces")
    tag = check_country(tag, "tag")
    if not any((root / directory).is_dir() for directory in module.CONTENT_DIRS):
        raise ValueError("no focus, decision or event directories under the mod root")
    defined, namespaces = module.scan_static(root, tag, [])
    hits = module.scan_log(path, tag, namespaces)
    report = module.build_report(tag, path, defined, namespaces, hits)
    counts = {}
    for kind, directory in zip(module.KINDS, module.CONTENT_DIRS, strict=True):
        data = report[kind]
        counts[kind] = {
            "input_status": "scanned" if (root / directory).is_dir() else "missing",
            "defined": data["defined"],
            "fired": data["fired"],
            "percent": data["percent"],
            "fired_not_found": len(data["fired_not_found"]),
        }
    summary = {"tag": tag, "counts": counts, "namespace_count": len(namespaces)}
    if section == "namespaces":
        return summary, namespaces
    key = "fired_list" if section == "fired" else section
    return summary, (
        {"kind": kind, "id": row} if key == "never_fired" else {"kind": kind, **row}
        for kind in module.KINDS
        for row in report[kind][key]
    )


def _economy_trend(module, path, _root, *, section, inflation_above, months) -> _REPORT:
    _check_section(section, "years", "sustained_inflation", "world")
    if months < 1 or not math.isfinite(inflation_above):
        raise ValueError("months must be positive and inflation_above must be finite")
    report, _ = module.build_report(path, inflation_above, months)
    condition = report["condition"]
    summary = {
        "status": report["status"],
        "flagged": len(condition["flagged_tags"]),
        "assessed": len(condition["assessed_tags"]),
        "unassessed": len(condition["unassessed_tags"]),
    }
    if section == "world":
        return summary, (
            {"year": year, "quartiles": values}
            for year, values in sorted(report["world_country_quartiles"].items())
        )
    countries = report["countries"]
    if section == "sustained_inflation":
        return summary, (
            {"tag": tag, **streak}
            for tag, country in countries.items()
            for streak in country["sustained_inflation"]
        )
    return summary, (
        {
            "tag": tag,
            "year": year,
            "inflation_window": country["longest_observed_inflation_window"],
            **values,
        }
        for tag, country in countries.items()
        for year, values in country["years"].items()
    )


def _benchmark_report(module, path, _root, *, section) -> _REPORT:
    _check_section(section, "world", "errors")
    if section == "errors":
        try:
            with module.VALIDATION_CONFIG.open(encoding="utf-8") as handle:
                noise = json.load(handle)["benchmark_errors"]["ignore_substrings"]
        except OSError, ValueError, KeyError, TypeError:
            raise ValueError("missing or invalid benchmark_errors config") from None
        if not isinstance(noise, dict) or not all(
            marker and isinstance(reason, str) and reason for marker, reason in noise.items()
        ):
            raise ValueError("invalid benchmark_errors.ignore_substrings")
        shapes, examples, dropped = module.error_groups(path, 0, noise)
        return {"lines": sum(shapes.values()), "noise_dropped": dropped}, (
            {"shape": shape, "count": count, "example": examples[shape]}
            for shape, count in shapes.most_common()
        )
    skip = frozenset(module.split_csv(module.DEFAULT_SKIP))
    run = module.load_run(path.name, path, skip)
    if not run.months:
        raise ValueError("no Monthly Benchmark lines")
    months = module.full_months(run.months)
    return {"partial_month_excluded": len(months) < len(run.months)}, (
        {"month": module.fmt_month(month), **module.world(run.months[month])} for month in months
    )


def _script_test_report(module, path, _root, *, section, min_runs) -> _REPORT:
    _check_section(section, "tests", "failures", "inconclusive", "didnt_run")
    if min_runs < 1:
        raise ValueError("min_runs must be positive")
    parsed = module.parse_report(module.read_lines(path))
    report = module.to_json(module.summarize([parsed], [str(path)], min_runs))
    tests = report["tests"]
    summary = {
        "verdict": report["verdict"],
        "over_threshold": report["over_threshold"],
        "resolved": len(tests),
        "inconclusive": len(report["inconclusive"]),
        "didnt_run": sum(map(len, report["didnt_run"].values())),
    }
    if section == "inconclusive":
        return summary, report[section]
    if section == "didnt_run":
        return summary, (
            {"bundle": bundle, "name": name}
            for bundle, names in report[section].items()
            for name in names
        )
    if section == "failures":
        return summary, (
            {"name": test["name"], **failure} for test in tests for failure in test["failures"]
        )
    return summary, ({k: v for k, v in test.items() if k != "failures"} for test in tests)


def _inspect_save(module, path, _root, *, tag, section) -> _REPORT:
    _check_section(section, "states", "resources")
    tag = check_country(tag, "tag")
    save = module.read_save(str(path), {tag}, False)
    if tag not in save.countries:
        raise ValueError(f"{tag} not in this save")
    block = save.countries[tag]
    politics = module._block(block, "politics", 2)
    variables = module._block(block, "variables", 2)
    summary = {
        "date": save.date,
        "tag": tag,
        "stability": module._value(block, "stability", 2),
        "war_support": module._value(block, "war_support", 2),
        "political_power": module._value(politics, "political_power", 3),
        "ruling_party": module._value(politics, "ruling_party", 3),
        "economy": {
            name: module._value(variables, name, 3)
            for names in module.ECONOMY.values()
            for name in names
        },
    }
    if section == "resources":
        return summary, (
            {"resource": name, **values}
            for name, values in sorted(module.resource_balance(block).items())
        )
    return summary, (
        {
            "id": key,
            "controller": state.controller,
            "category": state.category,
            "buildings": state.buildings,
        }
        for key, state in save.states.items()
        if state.owner == tag
    )


def _sections(module, path: Path) -> Iterable[dict]:
    structure = module.SaveStructure()
    with path.open(encoding="utf-8-sig") as handle:
        next(handle)
        for number, line in enumerate(handle, 2):
            top = structure.depth == 0 and structure.quote_line is None
            code = structure.scan(line, number)
            if top and (match := re.match(r"\s*(\w+)\s*=\s*\{", code)):
                yield {"name": match[1], "line": number}
    structure.finish()
    if structure.depth:
        raise ValueError(f"incomplete save: final brace depth {structure.depth}")


def _save_structure(module, path, _root) -> _REPORT:
    return {"bytes": path.stat().st_size}, _sections(module, path)


def _save_integrity(module, path, _root) -> _REPORT:
    snapshot = module.inspect(path)
    return {
        "bytes": snapshot.bytes,
        "country_blocks": snapshot.country_blocks,
        "alive_by_state_owner": snapshot.alive_by_state_owner,
        "final_depth": snapshot.final_depth,
        "valid": not snapshot.errors,
    }, snapshot.errors


_READERS: dict[str, Callable[..., _REPORT]] = {
    "focus_pacing": _focus_pacing,
    "content_coverage": _content_coverage,
    "economy_trend": _economy_trend,
    "benchmark_report": _benchmark_report,
    "script_test_report": _script_test_report,
    "inspect_save": _inspect_save,
    "save_structure": _save_structure,
    "save_integrity": _save_integrity,
}
_UPSTREAM = UpstreamModules("analysis", (*_READERS, "headless_run"))


def read_run_output(
    mod_root: Path,
    *,
    reader: str,
    path: str,
    uploads_dir: str | None,
    limit: int,
    offset: int,
    options: dict[str, Any],
) -> dict:
    """Check the file before importing a reader, then bound the page before IPC."""
    read = _READERS[reader]
    save = reader in ("inspect_save", "save_structure", "save_integrity")
    source = resolve_run_output(
        path, mod_root, Path(uploads_dir) if uploads_dir else None, save=save
    )
    max_mib = 512 if save else 256
    if source.stat().st_size > max_mib * 1024**2:
        raise ValueError(f"input exceeds {max_mib} MiB")
    if save:
        with source.open(encoding="utf-8-sig", errors="replace") as handle:
            if handle.readline(16).rstrip("\n") != "HOI4txt":
                raise ValueError("expected a HOI4txt save (save_as_binary=no)")
    limit = min(100, max(0, coerce_int(limit, name="limit", default=10)))
    offset = max(0, coerce_int(offset, name="offset", default=0))
    module = _UPSTREAM.load(mod_root, [reader])[reader]
    summary, rows = read(module, source, mod_root, **options)
    if "section" in options:
        summary["section"] = options["section"]
    page = []
    total = 0
    for total, row in enumerate(rows, 1):
        if offset < total <= offset + limit:
            page.append(row)

    def result(n: int) -> dict:
        return {
            "ok": True,
            **summary,
            "rows": page[:n],
            "total": total,
            "returned": n,
            "truncated": offset + n < total,
        }

    bounded = fit_prefix(result(len(page)), len(page), result)
    if page and not bounded["returned"]:
        return {"ok": False, "error": f"row at offset {offset} exceeds the response budget"}
    return enforce_budget(bounded, heavy_keys=("rows",))
