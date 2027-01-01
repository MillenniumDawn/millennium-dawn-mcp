"""Validation MCP tools.

* `validate(validator?, staged_only?, files?, severity_min?, limit?)` — run one or all validators
* `validate_list(limit?, offset?)` — enumerate available validators
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Optional

from ..analysis.issue_delta import DeltaResult, new_issue_dicts, prepare_baseline
from ..analysis.suppressions import SUPPRESSION_SOURCE, suppressed_count
from ..config import Settings
from ..util.pathing import resolve_scope_file
from ..util.response import coerce_int, enforce_budget, fit_prefix, paginate
from ..validators import (
    IMPLICIT_RUN_ALL_EXCLUDED,
    SEVERITY_RANK,
    SLOW_VALIDATORS,
    ValidatorRunner,
    available_validators,
    count_severities,
)
from .lint_validators import _upstream_args


def validate_list_tool(
    settings: Settings,
    *,
    limit: int | float | str | None = 200,
    offset: int | float | str | None = 0,
) -> dict:
    """List validators known to this mod checkout, with a bounded page."""
    try:
        limit = coerce_int(limit, name="limit", default=200)
        offset = coerce_int(offset, name="offset", default=0)
    except ValueError as exc:
        return enforce_budget({"ok": False, "error": str(exc)})

    infos = available_validators(settings.mod_root)
    all_validators = [
        {"name": v.name, "title": v.title, "title_source": v.title_source, "module": v.module_name}
        for v in infos
    ]
    validators, truncated, total = paginate(all_validators, offset=offset, limit=limit)
    return enforce_budget(
        {
            "ok": True,
            "total": total,
            "returned": len(validators),
            "truncated": truncated,
            "validators": validators,
        },
        page_keys=("validators",),
    )


def _apply_strict(counts: dict) -> dict:
    """Fold the warning count into error and zero it out, in place."""
    counts["error"] = counts.get("error", 0) + counts.get("warning", 0)
    counts["warning"] = 0
    return counts


def filter_and_cap(
    issues: list[dict],
    *,
    severity_min: str,
    limit: int,
) -> tuple[list[dict], bool, int]:
    """Apply severity floor + cap. Returns (kept, truncated, total_after_filter)."""
    floor = SEVERITY_RANK.get(severity_min, 0)
    filtered = [i for i in issues if SEVERITY_RANK.get(i.get("severity", "info"), 0) >= floor]
    total = len(filtered)
    if limit >= 0 and total > limit:
        return filtered[:limit], True, total
    return filtered, False, total


def _validation_result(
    result: dict, issues: list[dict], *, severity_min: str, limit: int, counts_only: bool
) -> dict:
    kept, truncated, total = filter_and_cap(issues, severity_min=severity_min, limit=limit)
    result["issues_total_after_filter"] = total
    result["truncated"] = truncated
    if counts_only:
        result.pop("issues", None)
    else:
        result["issues"] = kept

        def clipped(n: int) -> dict:
            return {
                **result,
                "issues": kept[:n],
                "issues_dropped": len(kept) - n,
                "truncated": True,
                "size_truncated": True,
            }

        if kept:
            result = fit_prefix(result, len(kept), clipped)

    bounded = enforce_budget(result, heavy_keys=("issues", "validators"))
    if bounded.get("validators_dropped"):
        bounded["truncated"] = True
    return bounded


def _set_delta_counts(per_validator: list[dict], delta: DeltaResult) -> None:
    # Credit each deduplicated issue to the validator that reported its final severity.
    by_owner: dict[str, list[dict]] = defaultdict(list)
    for issue, owner in zip(delta.issues, delta.owners, strict=True):
        by_owner[owner].append(issue)
    for entry in per_validator:
        if entry["ok"]:
            entry["counts"] = count_severities(by_owner[entry["name"]])


def validate_tool(
    settings: Settings,
    runner: ValidatorRunner,
    *,
    validator: Optional[str] = None,
    staged_only: bool = False,
    files: Optional[list[str]] = None,
    strict: bool = False,
    severity_min: str = "info",
    limit: int = 500,
    counts_only: bool = False,
    delta: bool = False,
    baseline: Optional[str] = None,
) -> dict:
    """Run validators and return structured issues.

    Args:
      validator     — name from `validate_list`; if omitted, runs every fast validator
      staged_only   — restrict to git-staged files (much faster for mid-edit checks)
      files         — scope to base mod paths; missing or overlay-owned files are errors
      strict        — treat warnings as errors in the summary counts
      severity_min  — "info" | "warning" | "error" — drop issues below this floor
      limit         — cap issues returned (counts remain accurate). Use -1 for no cap.
      counts_only   — skip the issues array entirely, return just per-validator counts
      delta         — return only issues absent from a baseline snapshot
      baseline      — snapshot file/directory or cached ref; required in delta mode
    """
    missing, overlay_files = _classify_scope_files(
        settings.mod_root, settings.submod_root, files or []
    )
    if missing:
        return enforce_budget(
            {"ok": False, "error": f"scope file not found: {missing[0]}", "missing": missing},
            heavy_keys=("missing",),
        )

    if overlay_files:
        return enforce_budget(
            {
                "ok": False,
                "error": "overlay scope files are unsupported; validators run against the base mod",
                "unsupported_overlay_files": overlay_files,
            },
            heavy_keys=("unsupported_overlay_files",),
        )

    prepared_baseline = None
    if delta:
        try:
            prepared_baseline = prepare_baseline(settings, baseline)
        except (FileNotFoundError, ImportError, ValueError) as exc:
            return enforce_budget({"ok": False, "error": str(exc)})

    validation_files = files
    if validator is None and files is not None:
        validation_files = [path for path in files if not _is_non_english_loc(path)]
        if files and not validation_files:
            skipped = {
                "ok": True,
                "skipped": "non-English localisation is excluded by default",
                "skipped_files": len(files),
                "skipped_slow": sorted(SLOW_VALIDATORS),
                "validators": [],
                "counts": {"error": 0, "warning": 0, "info": 0},
                "issues_total_after_filter": 0,
                "truncated": False,
            }
            if not counts_only:
                skipped["issues"] = []
            return enforce_budget(skipped, heavy_keys=("issues",))

    # The mod's CI gives some validators arguments that switch on further checks.
    mod_args = _upstream_args(settings.mod_root)

    def run(name: str, scope: Optional[list[str]]) -> dict:
        options: dict[str, Any] = {"args": mod_args[name]} if name in mod_args else {}
        return runner.run(name, staged_only=staged_only, files=scope, **options)

    if validator is not None:
        result = run(validator, files)
        if not result.get("ok"):
            return result
        issues = result.get("issues", [])
        if delta:
            try:
                delta_result = new_issue_dicts(
                    settings,
                    [(issue_dict, validator) for issue_dict in issues],
                    baseline,
                    prepared_baseline=prepared_baseline,
                )
            except (FileNotFoundError, ImportError, ValueError) as exc:
                return enforce_budget({"ok": False, "error": str(exc)})
            issues = delta_result.issues
            result["counts"] = count_severities(issues)
            result["unclassified"] = delta_result.unclassified
        if strict and "counts" in result:
            result["counts"] = _apply_strict(result["counts"])
        return _validation_result(
            result, issues, severity_min=severity_min, limit=limit, counts_only=counts_only
        )

    # Run-all path: skip the slow opt-in validators by default.
    infos = available_validators(settings.mod_root)
    targets = [v for v in infos if v.name not in SLOW_VALIDATORS | IMPLICIT_RUN_ALL_EXCLUDED]
    skipped_validators = {
        "skipped_slow": sorted(SLOW_VALIDATORS),
        "skipped_implicit": sorted(set(v.name for v in infos) & IMPLICIT_RUN_ALL_EXCLUDED),
    }
    if not targets:
        error = (
            "No default validators available. Use validate_list and select one by name."
            if infos
            else "No validators found in tools/validation/. Check MD_MOD_ROOT."
        )
        return enforce_budget({"ok": False, "error": error, "validators": [], **skipped_validators})

    aggregated: list[dict] = []
    issue_records: list[tuple[dict, str]] = []
    per_validator: list[dict] = []
    overall = {"error": 0, "warning": 0, "info": 0}

    results: Iterable[dict]
    if files is None and not staged_only and not delta and runner.mode == "isolated":
        results = runner.run_many([v.name for v in targets], args=mod_args)
    else:
        results = (run(v.name, validation_files) for v in targets)

    for v, result in zip(targets, results, strict=True):
        per_validator.append(
            {
                "name": v.name,
                "title": v.title,
                "ok": result.get("ok"),
                # Copied, not aliased: the strict fold below rewrites this dict,
                # and _apply_strict mutates in place -- without the copy it would
                # reach back into the runner's own result.
                "counts": dict(result.get("counts", {})),
                "error": result.get("error"),
                **({"elapsed_s": result["elapsed_s"]} if "elapsed_s" in result else {}),
                **({"unattributed": result["unattributed"]} if result.get("unattributed") else {}),
                **(
                    {
                        "suppressed": result["suppressed"],
                        "suppression_source": result["suppression_source"],
                    }
                    if result.get("suppressed")
                    else {}
                ),
            }
        )
        if not result.get("ok"):
            continue
        if delta:
            issue_records.extend((issue, v.name) for issue in result["issues"])
        else:
            aggregated.extend(result["issues"])
            for k, n in result["counts"].items():
                overall[k] = overall.get(k, 0) + n

    unclassified: Optional[int] = None
    if delta:
        try:
            delta_result = new_issue_dicts(
                settings, issue_records, baseline, prepared_baseline=prepared_baseline
            )
        except (FileNotFoundError, ImportError, ValueError) as exc:
            return enforce_budget({"ok": False, "error": str(exc)})
        aggregated = delta_result.issues
        unclassified = delta_result.unclassified
        overall = count_severities(aggregated)
        _set_delta_counts(per_validator, delta_result)

    if strict:
        overall = _apply_strict(overall)
        # And each per-validator breakdown, or it no longer sums to the strict
        # total and a caller reconciling the two sees inconsistent numbers.
        # Must come after the accumulation above, which reads the raw counts.
        for entry in per_validator:
            # Guarded the same way the single-validator path is: a validator
            # that failed to run has no counts, and folding {} would invent an
            # {"error": 0, "warning": 0} it never reported.
            if entry["counts"]:
                entry["counts"] = _apply_strict(entry["counts"])

    suppressed = sum(suppressed_count(v) for v in per_validator)
    unattributed = sum(v.get("unattributed", 0) for v in per_validator)

    summary: dict = {
        "ok": all(v["ok"] for v in per_validator),
        **skipped_validators,
        "validators": per_validator,
        "counts": overall,
    }
    if suppressed:
        summary["suppressed"] = suppressed
        summary["suppression_source"] = SUPPRESSION_SOURCE
    if unattributed:
        summary["unattributed"] = unattributed
    if unclassified is not None:
        summary["unclassified"] = unclassified
    return _validation_result(
        summary, aggregated, severity_min=severity_min, limit=limit, counts_only=counts_only
    )


def _classify_scope_files(
    mod_root: Path, submod_root: Path | None, files: list[str]
) -> tuple[list[str], list[str]]:
    """Classify missing and overlay-owned files before dispatching validators."""
    missing: list[str] = []
    overlay_files: list[str] = []
    overlay = submod_root
    try:
        distinct_overlay = overlay is not None and overlay.resolve() != mod_root.resolve()
    except OSError, RuntimeError:
        return [raw.replace("\\", "/") for raw in files], []
    for raw in files:
        path = raw.replace("\\", "/")
        try:
            found = None
            if distinct_overlay and overlay is not None:
                candidate = (overlay / Path(path)).resolve()
                try:
                    candidate.relative_to(overlay.resolve())
                except ValueError:
                    if candidate != resolve_scope_file(path, mod_root, None):
                        missing.append(path)
                        continue
                else:
                    if candidate.exists():
                        found = candidate
            if found is not None:
                if found.is_file():
                    overlay_files.append(path)
                else:
                    missing.append(path)
                continue
            found = resolve_scope_file(path, mod_root, None)
            if found is None or not found.is_file():
                missing.append(path)
        except OSError, RuntimeError:
            missing.append(path)
    return missing, overlay_files


def _is_non_english_loc(path: str) -> bool:
    normalized = path.replace("\\", "/").casefold()
    return (
        normalized.startswith("localisation/")
        and normalized.endswith(".yml")
        and not normalized.startswith("localisation/english/")
    )
