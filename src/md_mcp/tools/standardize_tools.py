"""In-memory wrappers for Millennium Dawn's upstream script standardizers.

Script kinds go through `standardize_api.standardize_text`; localisation goes
through the pure cores of upstream `standardize_localisation.py`
(`_parse_loc_file` / `_format_output`) plus a bounded scan of `CATEGORY_CONFIG`.
`LocalisationStandardizer` itself is never invoked — its `standardize_file`
entry point writes files. See docs/standardize-localisation.md.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path
from types import ModuleType
from typing import Iterator, Optional

from ..paradox import Node, ParseError, parse_string
from ..paradox.nodes import symbol_or_str
from ..util.encoding import UTF8_BOM
from ..util.pathing import PathAccessError, roots_for, validate_user_path
from ..util.response import bounded_text, coerce_int, enforce_budget, fit_prefix
from ..util.upstream_modules import UpstreamModules

SUPPORTED_KINDS: tuple[str, ...] = (
    "focus",
    "event",
    "decision",
    "idea",
    "mio",
    "technology",
    "history",
    "localisation",
)

_UPSTREAM_MODULES: tuple[str, ...] = (
    "standardize_api",
    "_common",
    "common_utils",
    "shared_utils",
    "standardize_decisions",
    "standardize_events",
    "standardize_focus_tree",
    "standardize_history",
    "standardize_ideas",
    "standardize_localisation",
    "standardize_mio",
    "standardize_technologies",
)
_MAX_DROPPED_KEYS_LISTED = 20
_MAX_LOCALISATION_INDEX_FILES = 5_000
_MAX_LOCALISATION_INDEX_BYTES = 256 * 1024 * 1024
_UPSTREAM = UpstreamModules("standardization", _UPSTREAM_MODULES)


def _load_standardize_api(mod_root: Path) -> ModuleType:
    """Load the upstream API and its sibling modules from this mod root."""
    return _UPSTREAM.load(mod_root, ("standardize_api",))["standardize_api"]


def _load_localisation_core(mod_root: Path) -> ModuleType:
    """Load upstream standardize_localisation (pure cores only) from this mod root."""
    return _UPSTREAM.load(mod_root, ("standardize_localisation",))["standardize_localisation"]


def _bounded_localisation_index(
    loc: ModuleType, mod_root: Path, submod_root: Optional[Path] = None
) -> dict:
    """Build upstream's category index with strict file-count and byte caps.

    A submod file shadows the base-mod file at the same relative path, so the
    caps count the effective file set.
    """
    index: dict[str, set[str]] = {category: set() for category in loc.SECTION_ORDER}
    roots = roots_for(mod_root, None, submod_root)
    scanned: dict[str, str] = {}
    total_bytes = 0

    def files(directory: Path, recursive: bool) -> Iterator[Path]:
        if not directory.is_dir():
            return
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    candidate = Path(entry.path)
                    if recursive and entry.is_dir(follow_symlinks=False):
                        yield from files(candidate, True)
                    elif entry.is_file() and candidate.suffix in {".txt", ".gui"}:
                        yield candidate
        except OSError:
            return

    for category, (dirs, patterns, recursive) in loc.CATEGORY_CONFIG.items():
        compiled = [re.compile(pattern, re.MULTILINE) for pattern in patterns]
        for rel_dir in dirs:
            for root in roots:
                for source in files(root / rel_dir, recursive):
                    rel = source.relative_to(root).as_posix()
                    if rel in scanned:
                        content = scanned[rel]
                    else:
                        if len(scanned) >= _MAX_LOCALISATION_INDEX_FILES:
                            raise ValueError(
                                "Localisation index scan exceeded "
                                f"{_MAX_LOCALISATION_INDEX_FILES} files."
                            )
                        scanned[rel] = ""
                        try:
                            size = source.stat().st_size
                            if total_bytes + size > _MAX_LOCALISATION_INDEX_BYTES:
                                raise ValueError(
                                    "Localisation index scan exceeded "
                                    f"{_MAX_LOCALISATION_INDEX_BYTES} bytes."
                                )
                            total_bytes += size
                            content = source.read_text(encoding="utf-8-sig", errors="replace")
                        except OSError:
                            continue
                        scanned[rel] = content
                    for regex in compiled:
                        for match in regex.finditer(content):
                            token = match.group(1)
                            if token:
                                index[category].add(token)
    return index


def _localisation_categories(
    loc: ModuleType, entries: list, file_stem: str, index: dict
) -> dict[str, int]:
    """Per-section key counts, mirroring upstream standardize_file's summary."""
    tag = loc._extract_tag(file_stem)
    anchor = f"{tag}_focus_tree" if tag else None
    raw: dict[str, int] = {}
    for entry in entries:
        if not entry.key or entry.key == anchor:
            continue
        category = loc._find_category(entry.key, index, None)
        raw[category] = raw.get(category, 0) + 1
    ordered = {cat: raw[cat] for cat in loc.SECTION_ORDER if cat in raw}
    return {cat: raw[cat] for cat in raw if cat not in ordered} | ordered


def _standardize_localisation(
    mod_root: Path,
    text: str,
    file_stem: str,
    had_bom: bool,
    norm_path: Optional[str],
    submod_root: Optional[Path] = None,
    start: int = 0,
) -> dict:
    """Reorganise one localisation file in memory; never writes.

    The categorization index follows upstream's CATEGORY_CONFIG with a bounded
    scan. Upstream's whole-mod reference scan is skipped, so its Unreferenced
    bucket stays empty. Contract in docs/standardize-localisation.md.
    """
    try:
        loc = _load_localisation_core(mod_root)
    except ImportError as exc:
        return _upstream_import_error(mod_root, exc)

    lines = text.splitlines()
    header_index = next(
        (i for i, line in enumerate(lines) if re.match(r"^\s*l_[A-Za-z0-9_]+\s*:", line)),
        None,
    )
    if header_index is None:
        return {
            "ok": False,
            "kind": "localisation",
            "error": "No language header found (expected `l_english:`).",
        }
    # Upstream expects the header first; keep any author comments above it.
    prefix = lines[:header_index]
    try:
        index = _bounded_localisation_index(loc, mod_root, submod_root)
        header, entries = loc._parse_loc_file("\n".join(lines[header_index:]))
        standardized = loc._format_output(header, entries, index, file_stem, None)
        categories = _localisation_categories(loc, entries, file_stem, index)
    except Exception as exc:
        return {"ok": False, "kind": "localisation", "error": str(exc)}
    if prefix:
        standardized = "\n".join(prefix) + "\n" + standardized

    txt = standardized.removeprefix("\ufeff")
    result: dict = {
        "ok": True,
        "kind": "localisation",
        "changed": txt != text or had_bom,
        "categories": categories,
    }
    if norm_path is not None:
        result["file"] = norm_path
    if had_bom:
        result["had_bom"] = True
        result["note"] = (
            "input had a UTF-8 BOM and the standardizer output has none; upstream "
            "writes localisation with a UTF-8 BOM — keep the BOM when writing the file back"
        )
    return bounded_text(result, txt, offset=start)


def standardize_tool(
    mod_root: Path,
    submod_root: Optional[Path] = None,
    *,
    content: Optional[str] = None,
    path: Optional[str] = None,
    content_type: Optional[str] = None,
    offset: int | float | str | None = None,
) -> dict:
    """Standardize text in memory with an upstream standardizer; never write files.

    `offset` pages a long result: it is a character offset into the standardized
    text, and a clipped response reports where the next page starts.
    """
    try:
        start = coerce_int(offset, name="offset", default=0)
    except ValueError as exc:
        return enforce_budget({"ok": False, "error": str(exc)})
    if (content is None) == (path is None):
        return {"ok": False, "error": "Provide exactly one of content= or path=."}

    normalized_type = content_type.strip().lower() if content_type else None
    if normalized_type is not None and normalized_type not in SUPPORTED_KINDS:
        supported = ", ".join(SUPPORTED_KINDS)
        return {
            "ok": False,
            "error": f"Unsupported content_type '{content_type}'. Supported types: {supported}.",
        }
    if content is not None and normalized_type is None:
        return {
            "ok": False,
            "error": "content_type is required for content=; path= can detect the type.",
        }

    norm_path: Optional[str] = None
    file_stem = ""
    if path is not None:
        roots = roots_for(mod_root, None, submod_root)
        try:
            source_path = validate_user_path(
                path,
                roots,
                extensions={".txt", ".yml"},
                require_file=True,
            )
        except (PathAccessError, OSError, RuntimeError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        # validate_user_path guarantees the path sits under one of the roots
        owner = next(r for r in roots if source_path.is_relative_to(r.resolve()))
        norm_path = source_path.relative_to(owner.resolve()).as_posix()
        file_stem = source_path.stem
        try:
            raw = source_path.read_bytes()
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        had_bom = raw.startswith(UTF8_BOM)
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            return {
                "ok": False,
                "error": (f"Invalid UTF-8 at byte {exc.start} ({exc.reason}) in {norm_path}."),
            }
        # Upstream kind_for_path routes .txt paths only; .yml belongs to the
        # localisation standardizer.
        kind = normalized_type or ("localisation" if norm_path.lower().endswith(".yml") else None)
        if kind is None:
            try:
                kind = _load_standardize_api(mod_root).kind_for_path(norm_path)
            except ImportError as exc:
                return _upstream_import_error(mod_root, exc)
    else:
        assert normalized_type is not None  # checked above for content mode
        kind = normalized_type
        assert content is not None
        had_bom = content.startswith("\ufeff")
        text = content.removeprefix("\ufeff")

    if kind not in SUPPORTED_KINDS:
        return {
            "ok": False,
            "error": f"Could not detect a standardizer kind for path '{norm_path}'.",
        }

    if kind == "localisation":
        if norm_path is not None and not norm_path.lower().endswith(".yml"):
            return {
                "ok": False,
                "error": (
                    f"The localisation standardizer applies to .yml files, got '{norm_path}'."
                ),
            }
        return _standardize_localisation(
            mod_root, text, file_stem, had_bom, norm_path, submod_root, start
        )

    try:
        api = _load_standardize_api(mod_root)
    except ImportError as exc:
        return _upstream_import_error(mod_root, exc)
    try:
        standardized = api.standardize_text(kind, text, str(mod_root))
    except Exception as exc:
        return {"ok": False, "kind": kind, "error": str(exc)}

    txt = (text if standardized is None else standardized).removeprefix("\ufeff")
    if txt != text and (error := _check_changes(kind, text, txt)) is not None:
        return error
    result = {"ok": True, "kind": kind, "changed": txt != text or had_bom}
    return bounded_text(result, txt, offset=start)


# Focus and MIO formatters combine these siblings, but never prerequisites or options.
_MERGED_FOCUS_BLOCKS = {
    "allow_branch",
    "search_filters",
    "joint_trigger",
    "available",
    "bypass",
    "cancel",
    "completion_reward",
    "completion_reward_joint_originator",
    "completion_reward_joint_member",
    "select_effect",
    "bypass_effect",
}
_MERGED_TRAIT_BLOCKS = {"equipment_bonus", "production_bonus", "organization_modifier"}
# Blocks the formatters remove on purpose when they run nothing but `log` lines. An
# empty block anywhere else can matter: `random_list = { 80 = { } ... }`, an empty idea.
_DROPPED_FOCUS_BLOCKS = {
    "available",
    "bypass",
    "cancel",
    "mutually_exclusive",
    "completion_reward",
    "select_effect",
    "bypass_effect",
}
_DROPPED_EFFECT_BLOCKS = {
    "complete_effect",
    "remove_effect",
    "timeout_effect",
    "cancel_effect",
    "on_add",
    "on_remove",
}

type _Key = tuple[tuple[str, ...], str]


def _mergeable(parent: Node, name: str) -> bool:
    match (parent.name or "").lower():
        case "focus" | "shared_focus" | "joint_focus":
            return name in _MERGED_FOCUS_BLOCKS
        case "trait" | "initial_trait":
            return name in _MERGED_TRAIT_BLOCKS
    return False


def _idea_names(node: Node) -> list[str]:
    """History folds scalar ideas and deduplicates lists within one parent."""
    if (idea := symbol_or_str(node)) is not None:
        return [idea.lower()]
    names = []
    for item in node.children():
        if not item.name or item.operator is not None:
            return []
        names.append(item.name.lower())
    return names


def _droppable(parent: Node, block: Node) -> bool:
    match (parent.name or "").lower():
        case "focus" | "shared_focus" | "joint_focus":
            names = _DROPPED_FOCUS_BLOCKS
        case _:
            names = _DROPPED_EFFECT_BLOCKS
    return (block.name or "").lower() in names and _holds_only_logs(block)


def _holds_only_logs(node: Node) -> bool:
    """True for an empty block, or one with nothing in it but `log` lines."""
    return all(
        _holds_only_logs(child)
        if isinstance(child.value, list)
        else child.operator is not None and (child.name or "").lower() == "log"
        for child in node.children()
    )


def _keys(text: str, *, skip_log_only: bool = False) -> Counter[_Key] | None:
    """Count keys by path and shape without comparing scalar values or order.

    `skip_log_only` leaves out the log-only blocks upstream removes on purpose;
    it applies to the input side only.
    """
    try:
        root = parse_string(text)
    except ParseError, RecursionError, ValueError:
        return None
    keys: Counter[_Key] = Counter()

    def walk(node: Node, path: tuple[str, ...]) -> None:
        merged: set[str] = set()
        ideas: set[str] = set()
        for child in node.children():
            name = (child.name or "[]").lower()
            key = (*path, name)
            if name == "add_ideas" and (names := _idea_names(child)):
                ideas.update(names)
            elif isinstance(child.value, list):
                if skip_log_only and _droppable(node, child):
                    continue
                if name not in merged:
                    keys[key, "block"] += 1
                if _mergeable(node, name):
                    merged.add(name)
                walk(child, key)
            elif child.operator is None:
                keys[key, "bare"] += 1
            elif name != "log":
                keys[key, "scalar"] += 1
        for idea in ideas:
            keys[(*path, "add_ideas", idea), "bare"] += 1

    walk(root, ())
    return keys


def _check_changes(kind: str, before: str, after: str) -> dict | None:
    old = _keys(before, skip_log_only=True)
    if old is None:
        return {
            "ok": False,
            "kind": kind,
            "error": "Cannot parse the input to check the standardizer's changes.",
        }
    new = _keys(after)
    dropped: Counter[str] = Counter()
    if new is None:
        dropped["(standardized output no longer parses)"] = 1
    else:
        for (path, _), count in (old - new).items():
            dropped["/".join(path)] += count
    if not dropped:
        return None

    total = dropped.total()
    sample = [
        f"{key} (x{count})" if count > 1 else key
        for key, count in sorted(dropped.items())[:_MAX_DROPPED_KEYS_LISTED]
    ]

    def report(n: int) -> dict:
        return {
            "ok": False,
            "kind": kind,
            "error": "The upstream standardizer dropped content. No text was returned.",
            "dropped_total": total,
            "dropped_keys": sample[:n],
            "dropped_keys_truncated": n < len(dropped),
        }

    size = len(sample)
    return enforce_budget(fit_prefix(report(size), size, report), heavy_keys=("dropped_keys",))


def _upstream_import_error(mod_root: Path, exc: ImportError) -> dict:
    return {
        "ok": False,
        "error": (
            f"Upstream standardization API not found under {mod_root}/tools/standardization "
            f"({exc}); is this a Millennium-Dawn checkout with the standardization tools?"
        ),
    }
