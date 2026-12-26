"""Generate a bounded localisation stub for selected focus and event ids."""

from __future__ import annotations

from pathlib import Path
from typing import Collection, Optional

from ..config import Settings
from ..content_registry import classify_content_path
from ..indexes import DecisionCategoryIndex, EventIndex, FocusIndex, LocalisationIndex
from ..indexes.localisation import _parse_loc_file
from ..paradox.ast_cache import parse_cached
from ..paradox.nodes import Node, node_line, symbol_or_str
from ..paradox.schema import (
    extract_focus_records,
    find_event_nodes,
    is_ai_only_decision,
    iter_decision_definitions,
    iter_event_definitions,
    iter_idea_definitions,
)
from ..util.index_anchor import select_indexed_anchor
from ..util.line_numbers import line_starts
from ..util.pathing import contained, is_under_vanilla, resolve_scope_file, roots_for
from ..util.response import coerce_int, enforce_budget, fit_prefix, paginate
from .loc import LOC_KEY, loc_text


def generate_missing_loc_tool(
    settings: Settings,
    focus_index: FocusIndex,
    event_index: EventIndex,
    loc_index: LocalisationIndex,
    category_index: DecisionCategoryIndex,
    *,
    focus_ids: Optional[list[str]] = None,
    event_ids: Optional[list[str]] = None,
    lang: str = "en",
    limit: int = 200,
    offset: int = 0,
    bom_prefix: bool = False,
    file: Optional[str] = None,
    target_file: Optional[str] = None,
) -> dict:
    """Return missing focus/event localisation as YAML text; never writes files."""
    try:
        limit = coerce_int(limit, name="limit", default=200)
        offset = coerce_int(offset, name="offset", default=0)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if limit <= 0:
        return {"ok": False, "error": "limit must be positive"}
    if lang != "en":
        return {
            "ok": False,
            "error": "generate_missing_loc currently supports English only (lang='en').",
        }
    if file:
        if focus_ids or event_ids:
            return {"ok": False, "error": "Use file= or focus_ids=/event_ids=, not both."}
        return _generate_file_missing_loc(
            settings, loc_index, category_index, file, target_file, limit, offset
        )
    if target_file:
        return {"ok": False, "error": "target_file= requires file=."}
    if not focus_ids and not event_ids:
        return {"ok": False, "error": "Provide file=, focus_ids= or event_ids=."}

    candidates: dict[str, str] = {}
    unresolved: list[str] = []
    failures: list[str] = []
    for ident in dict.fromkeys(focus_ids or []):
        record = focus_index.resolve(ident)
        if record is None:
            unresolved.append(f"focus:{ident}")
            continue
        _add_focus_keys(ident, candidates)

    for ident in dict.fromkeys(event_ids or []):
        record = event_index.resolve(ident)
        if record is None:
            unresolved.append(f"event:{ident}")
            continue
        source_path = resolve_scope_file(
            record["file"], settings.mod_root, settings.vanilla_path, settings.submod_root
        )
        if source_path is None:
            failures.append(f"event:{ident}: source file unavailable")
            continue
        try:
            source = Path(source_path)
            _source, root = parse_cached(
                source,
                close_blocks_at_eof=is_under_vanilla(source, settings.vanilla_path),
            )
            nodes = find_event_nodes(root, ident)
            node = select_indexed_anchor(
                [(node_line(candidate, line_starts(_source)), candidate) for candidate in nodes],
                line=record.get("line"),
                kind="Event",
                ident=ident,
            )
        except Exception as exc:
            failures.append(f"event:{ident}: could not read event details ({type(exc).__name__})")
            continue
        _add_event_keys(node, ident, candidates, failures)

    return _missing_page(
        {"ok": True, "lang": lang, "unresolved": unresolved[:50], "failures": failures[:50]},
        _missing_keys(candidates, loc_index),
        offset,
        limit,
        header=True,
        bom_prefix=bom_prefix,
    )


def _generate_file_missing_loc(
    settings: Settings,
    loc_index: LocalisationIndex,
    category_index: DecisionCategoryIndex,
    file: str,
    target_file: Optional[str],
    limit: int,
    offset: int,
) -> dict:
    """Generate bounded file-scoped keys, using AST projections and read-only inputs."""
    source_path = resolve_scope_file(
        file, settings.mod_root, settings.vanilla_path, settings.submod_root
    )
    if source_path is None:
        return {"ok": False, "error": f"Source file not found within configured roots: {file}"}
    try:
        source = Path(source_path)
        _text, root = parse_cached(
            source, close_blocks_at_eof=is_under_vanilla(source, settings.vanilla_path)
        )
    except Exception as exc:
        return {"ok": False, "error": f"Could not parse source file ({type(exc).__name__})."}

    roots = roots_for(settings.mod_root, settings.vanilla_path, settings.submod_root)
    base = next(path.resolve() for path in roots if source.is_relative_to(path.resolve()))
    found = _file_candidates(source.relative_to(base).as_posix(), root, category_index)
    if found is None:
        return {
            "ok": False,
            "error": "Source file type is unsupported or contains no supported definitions.",
        }
    candidates, failures = found

    target_keys: set[str] = set()
    target_exists = False
    if target_file:
        try:
            existing = _target_keys(settings, target_file)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        target_exists = existing is not None
        target_keys = existing or set()
    return _missing_page(
        {
            "ok": True,
            "file": file,
            "target_file": target_file,
            "lang": "en",
            "target_exists": target_exists,
            "failures": failures[:50],
        },
        _missing_keys(candidates, loc_index, target_keys),
        offset,
        limit,
        header=not target_exists,
        bom_prefix=not target_exists,
    )


def _file_candidates(
    file: str, root: Node, category_index: DecisionCategoryIndex
) -> Optional[tuple[dict[str, str], list[str]]]:
    """`({key: placeholder}, failures)` for the definitions in `file`, None when it has none.

    Hidden events and ideas are definitions too: a file of them is complete without any key.
    """
    kind = classify_content_path(file.lower())
    candidates: dict[str, str] = {}
    failures: list[str] = []
    found = False
    if kind == "focus":
        for record in extract_focus_records(root):
            found = True
            _add_focus_keys(record["id"], candidates)
    elif kind == "event":
        for node, ident in iter_event_definitions(root):
            found = True
            _add_event_keys(node, ident, candidates, failures)
    elif kind == "idea" or any(child.name == "ideas" for child in root.children()):
        for node, category, _slot in iter_idea_definitions(root):
            found = True
            if category != "hidden_ideas":
                _add_named_keys(node, "idea", candidates)
    elif kind in ("decision", "decision_category"):
        found = _add_decision_keys(root, category_index if kind == "decision" else None, candidates)
    return (candidates, failures) if found else None


def _add_decision_keys(
    root: Node, category_index: DecisionCategoryIndex | None, candidates: dict[str, str]
) -> bool:
    """Category definitions carry their own gates; decision files inherit them by id."""
    hidden = set()
    found = False
    for node in root.children():
        if not node.name or not isinstance(node.value, list):
            continue
        found = True
        category = category_index.resolve(node.name) if category_index is not None else None
        if is_ai_only_decision(node) or (category and category["ai_only"]):
            hidden.add(node.name)
        else:
            _add_named_keys(node, "category", candidates)
    if category_index is not None:
        for node, parent in iter_decision_definitions(root):
            if parent not in hidden and not is_ai_only_decision(node):
                _add_named_keys(node, "decision", candidates)
    return found


def _add_focus_keys(ident: str, candidates: dict[str, str]) -> None:
    title = ident.split("_", 1)[-1].replace("_", " ").title()
    candidates.setdefault(ident, title)
    candidates.setdefault(f"{ident}_desc", "TODO: focus description.")


def _add_named_keys(node: Node, kind: str, candidates: dict[str, str]) -> None:
    # `name = X` makes the game show X and X_desc in place of the definition's own keys.
    key = symbol_or_str(node.get("name")) or node.name
    if key is None:
        return
    candidates.setdefault(key, key.replace("_", " ").title())
    desc = symbol_or_str(node.get("desc")) or f"{key}_desc"
    candidates.setdefault(desc, f"TODO: {kind} description.")


def _add_event_keys(
    node: Node, ident: str, candidates: dict[str, str], failures: list[str]
) -> None:
    """Add the title, desc and option keys one event refers to."""
    hidden = symbol_or_str(node.get("hidden")) == "yes"
    for field, value in (("title", f"Event: {ident}"), ("desc", "TODO: event description.")):
        entries = node.get_all(field)
        if not entries and not hidden:
            failures.append(f"event:{ident}: {field} localisation key is missing")
        for entry in entries:
            # Triggered variants are `title = { trigger = { ... } text = KEY }`.
            key = symbol_or_str(entry) or symbol_or_str(entry.get("text"))
            if key:
                candidates.setdefault(key, value)
            else:
                failures.append(f"event:{ident}: {field} has no scalar or text key")
    for option in node.get_all("option"):
        key = symbol_or_str(option.get("name"))
        if key:
            candidates.setdefault(key, key.rpartition(".")[2].replace("_", " ").title())
        else:
            # Reported so the generated text cannot claim to be complete.
            failures.append(f"event:{ident}: option localisation key is non-scalar")


def _target_keys(settings: Settings, target_file: str) -> Optional[set[str]]:
    """Keys already in `target_file`, or None when it does not exist yet."""
    target = Path(target_file)
    if not target.name.lower().endswith("_l_english.yml") or not {
        "localisation",
        "english",
    }.issubset(part.lower() for part in target.parts):
        raise ValueError(
            "target_file must be an English localisation path ending in _l_english.yml."
        )
    path = resolve_scope_file(target_file, settings.mod_root, None, settings.submod_root)
    if path is None:
        roots = roots_for(settings.mod_root, None, settings.submod_root)
        if all(contained(root, target_file) is None for root in roots):
            raise ValueError("target_file escapes configured content roots.")
        return None
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as exc:
        raise ValueError(
            f"Could not read target localisation file ({type(exc).__name__})."
        ) from exc
    return {entry["key"] for entry in _parse_loc_file(text, path.name)["keys"]}


def _missing_keys(
    candidates: dict[str, str], loc_index: LocalisationIndex, known: Collection[str] = ()
) -> list[dict]:
    """`{key, value}` for each candidate that has no English text and is not in `known`."""
    # `[GetSomething]` calls and literal text are shown as they are; neither is a YAML key.
    return [
        {"key": key, "value": value}
        for key, value in sorted(candidates.items())
        if LOC_KEY.fullmatch(key) and key not in known and loc_index.resolve(key, "en") is None
    ]


def _missing_page(
    base: dict, missing: list[dict], offset: int, limit: int, *, header: bool, bom_prefix: bool
) -> dict:
    """`base` plus the stub for one page of `missing`, cut to what one response holds.

    `txt` carries every key and value, so `loc_yml_keys` goes before any text does.
    """
    start = max(0, offset)
    selected, _, total = paginate(missing, offset=start, limit=limit)
    # Pages are joined into one file, so only the first one opens it.
    header, bom_prefix = header and start == 0, bom_prefix and start == 0
    has_gaps = bool(base["failures"] or base.get("unresolved"))

    def page(count: int, with_keys: bool = False) -> dict:
        end = start + count
        complete = start == 0 and end >= total and not has_gaps
        result = {
            **base,
            "total": total,
            "returned": count,
            "truncated": end < total,
            "next_offset": end if end < total else None,
            "complete": complete,
            "partial": not complete,
            "bom_prefix": bom_prefix,
            "txt": loc_text(
                selected[:count], lang="l_english", include_header=header, bom_prefix=bom_prefix
            ),
            "txt_truncated": count < len(selected),
            "note": "Generated text only; review and write it explicitly.",
        }
        if end < total:
            result["note"] += (
                " Get every page before writing one: written keys are no longer missing,"
                " so a later offset would skip others."
            )
        if with_keys:
            return {**result, "loc_yml_keys": selected}
        return {**result, "loc_yml_keys_dropped": count, "size_truncated": True}

    filled = fit_prefix(page(len(selected), with_keys=True), len(selected), page)
    if selected and not filled["returned"]:
        # Following next_offset from an empty page would never end.
        return {"ok": False, "error": f"missing key {start} is too long to return"}
    return enforce_budget(filled, heavy_keys=("failures", "unresolved", "txt"))
