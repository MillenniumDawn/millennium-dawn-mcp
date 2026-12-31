"""Reverse query: names defined in one file that nothing references.

What counts as a use of an idea or a scripted localisation name follows the checkout's
`find_idea_references.py` and `find_scripted_loc_references.py`, with copies of their
rules for a checkout without them. The uses those scripts miss are added here.
`scripted_effect` and `scripted_trigger` have no upstream finder: they use the
`find_references` semantics plus the tooltip, meta template, and allowlist rules
of `validate_unused_scripted`.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import stat
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..content_registry import REFERENCE_PATTERNS
from ..indexes.base import GenericTxtIndex
from ..paradox import ParseError, parse_string
from ..paradox.nodes import Node, node_line, symbol_or_str
from ..util.line_numbers import line_starts, pos_to_line
from ..util.pathing import roots_for, validate_user_path
from ..util.response import coerce_int, enforce_budget, paginate
from ..util.upstream_modules import UpstreamModules
from .refs import _SCRIPT_TOKEN_RE
from .text_cache import read_text

KINDS = ("idea", "scripted_loc", "scripted_effect", "scripted_trigger")
MAX_SAMPLES = 3
SNIPPET_CHARS = 120

_WORD = re.compile(r"\w+")
# Turns ASCII text into its word runs with `translate` and `split`, twice as fast as a regex.
_ASCII_NON_WORDS = {code: " " for code in range(128) if not _WORD.match(chr(code))}

# The rules of find_idea_references.py.
_IDEA_DIRS = ("common", "events", "history")
_IDEA_PATTERNS = (
    "add_ideas",
    "remove_ideas",
    "has_idea",
    "swap_ideas",
    "modify_ideas",
    "add_timed_idea",
    "remove_timed_idea",
    r"idea.*=",
    r"=\s*idea",
)
_IDEA_BLOCK = re.compile(
    r"\b(?:add_ideas|remove_ideas|swap_ideas|modify_ideas|add_timed_idea|remove_timed_idea)\b"
)
# `remove_ideas = tribute_idea_[THISTAG]` references every idea with that prefix.
_IDEA_META_REF = re.compile(r"=\s*(\w+)\[")
# Uses it does not know are `token:NAME` and the lists that declare those tokens.
_TOKEN_LISTS = "common/synchronized_dynamic_tokens/"
_IDEA_TAGS = "common/idea_tags"

_LOC_DIR = "localisation"
# find_scripted_loc_references.py counts the bare name in these.
_LOC_DIRS = (
    "interface",
    "events",
    "common/decisions",
    "common/national_focus",
    "common/scripted_effects",
    "common/on_actions",
    "common/focuses",
    "common/scripted_guis",
    "gfx/interface",
)
# A text anywhere can use the name in brackets, alone or after a scope: `[ROOT.NAME]`.
_TEXT_DIRS = ("interface", "gfx/interface", "events", "common", "history")
_TEXT_SUFFIXES = (".txt", ".gui", ".gfx", ".yml")
_BRACKETED = re.compile(r"\[([^\[\]]*)\]")

# validate_unused_scripted.py scans these, `.txt` only.
_CALL_DIRS = ("common", "events", "history")
# `_named_definition_pattern` with the name left open and the tail as a lookahead.
_CALL = re.compile(r'(?<![\w.])("\w+"|\w+)(?![\w.])(?=\s*=\s*(?:\{|[^\s{}#]))')
_CUSTOM_TOOLTIP = re.compile(r"custom_(?:effect|trigger)_tooltip\s*=\s*(\w+)")
# validator_common.py: `set_leader_[TAG] = yes` and `"[?x]_suffix"` in meta blocks.
_META_TEMPLATE = re.compile(
    r"(?<![/\"])\b([A-Za-z_][A-Za-z0-9_.]*(?:\[[A-Za-z_][A-Za-z0-9_]*\][A-Za-z0-9_.]*)+)"
)
_QUOTED_META_TEMPLATE = re.compile(r'"([^"]*\[[^\]]+\][^"]*)"')
_META_VARIABLE = re.compile(r"\[[^\]]+\]")

Hit = tuple[str, int, str]
# Folders to scan, each with the file suffixes to read there.
Specs = tuple[tuple[str, tuple[str, ...]], ...]
# Takes the relative path and the text of a file.
Search = Callable[[str, str], Iterator[Hit]]
_FINDERS = UpstreamModules(
    "analysis",
    (
        "find_idea_references",
        "find_scripted_loc_references",
        "_shared",
        "_reference_finder",
        "shared_utils",
    ),
)


@dataclass
class Analysis:
    """Reference counts and samples for every name one file defines."""

    file: str
    names: list[str]
    counts: dict[str, int]
    samples: dict[str, list[dict]]
    allowlisted: frozenset[str] = frozenset()


def find_unreferenced(
    mod_root: Path,
    kind: str,
    file: str,
    *,
    submod_root: Path | None = None,
    indexes: Mapping[str, GenericTxtIndex],
    limit: int | float | str | None = 200,
    offset: int | float | str | None = 0,
    include_hits: bool = False,
) -> dict:
    """Names defined in `file` that no other scanned file references, paged."""
    try:
        limit = max(coerce_int(limit, name="limit", default=200), 0)
        offset = max(coerce_int(offset, name="offset", default=0), 0)
        analysis = analyse(
            mod_root, kind, file, submod_root=submod_root, indexes=indexes, samples=include_hits
        )
    except (ValueError, OSError, RuntimeError) as exc:
        return enforce_budget({"ok": False, "kind": kind, "file": file, "error": str(exc)})

    counts = analysis.counts
    idle = [name for name in analysis.names if not counts[name]]
    unreferenced = [name for name in idle if name not in analysis.allowlisted]
    allowlisted = [name for name in idle if name in analysis.allowlisted]
    referenced = [name for name in analysis.names if counts[name]]
    page, truncated, _ = paginate(unreferenced, offset, limit)
    result: dict = {
        "ok": True,
        "kind": kind,
        "file": analysis.file,
        "total": len(analysis.names),
        "referenced": len(referenced),
        "unreferenced_total": len(unreferenced),
        "returned": len(page),
        "offset": offset,
        "limit": limit,
    }
    if allowlisted:
        allowlisted_page, more_allowlisted, _ = paginate(allowlisted, offset, limit)
        truncated = truncated or more_allowlisted
        result.update(allowlisted_total=len(allowlisted), allowlisted=allowlisted_page)
    if include_hits:
        hit_page, more_hits, _ = paginate(referenced, offset, limit)
        truncated = truncated or more_hits
        result["hits"] = [
            {"name": name, "count": counts[name], "samples": analysis.samples[name]}
            for name in hit_page
        ]
    result.update(truncated=truncated, unreferenced=page)
    result = enforce_budget(result, heavy_keys=("hits", "allowlisted", "unreferenced"))
    if "unreferenced_dropped" in result:
        result["returned"] = 0
    if any(f"{key}_dropped" in result for key in ("hits", "allowlisted", "unreferenced")):
        result["truncated"] = True
    return result


def _index_path(path: str) -> str:
    """Convert native index keys to the slash form used by the scan."""
    return Path(path).as_posix()


def _load_finder(mod_root: Path, module_name: str) -> Any:
    """The checkout's finder, whose rules win over the copies here. None without one."""
    try:
        return _FINDERS.load(mod_root, (module_name,))[module_name]
    except ImportError:
        return None


def analyse(
    mod_root: Path,
    kind: str,
    file: str,
    *,
    submod_root: Path | None,
    indexes: Mapping[str, GenericTxtIndex],
    samples: bool,
) -> Analysis:
    """Count references to every name `file` defines. Raises `ValueError` on bad input."""
    if kind not in KINDS:
        raise ValueError(f"Unknown kind {kind!r}. Use one of: {list(KINDS)}")
    roots = roots_for(mod_root, None, submod_root)
    if Path(file).is_absolute():
        raise ValueError(f"{file!r} must be a mod-relative path")
    path = validate_user_path(file, roots, extensions={".txt"}, require_file=True)
    root = next(r for r in roots if path.is_relative_to(r.resolve()))
    relpath = path.relative_to(root.resolve()).as_posix()

    if kind == "scripted_loc":
        records = [(name, relpath, line) for name, line in _defined_texts(path, relpath)]
    else:
        index = indexes[kind]
        # Index paths can use native Windows separators, including when restored
        # from an existing cache. Keep the original key for index lookups.
        errors = [e["error"] for e in index.parse_errors() if _index_path(e["file"]) == relpath]
        if errors:
            raise ValueError(f"{relpath} could not be parsed: {errors[0]}")
        records = [
            (rec["id"], _index_path(indexed), rec["line"])
            for indexed in index.list_files()
            for rec in index.records_for_file(indexed)
        ]
    names = list(dict.fromkeys(name for name, rel, _ in records if rel == relpath))
    counts = dict.fromkeys(names, 0)
    sampled: dict[str, list[dict]] = {name: [] for name in names}
    if names:
        wanted = frozenset(names)
        definitions = frozenset(record for record in records if record[0] in wanted)
        if kind == "idea":
            specs, search = _idea_scan(mod_root, wanted)
        elif kind == "scripted_loc":
            specs, search = _loc_scan(mod_root, wanted)
        else:
            specs, search = _call_scan(kind, wanted)
        for rel, text in _walk(roots, specs):
            for name, number, line in search(rel, text):
                if (name, rel, number) in definitions:
                    continue
                counts[name] += 1
                if samples and len(sampled[name]) < MAX_SAMPLES:
                    snippet = line.strip()[:SNIPPET_CHARS]
                    sampled[name].append({"file": rel, "line": number, "snippet": snippet})
    allowlisted: frozenset[str] = frozenset()
    if kind == "idea":
        allowlisted = _slot_ideas(roots, indexes[kind], names)
    elif kind != "scripted_loc":
        allowlisted = _allowlisted(mod_root, names, relpath)
    return Analysis(relpath, names, counts, sampled, allowlisted)


def _allowlisted(mod_root: Path, names: list[str], relpath: str) -> frozenset[str]:
    """Names `validation_config.json` marks as engine hooks or pending; none without the file."""
    try:
        config = json.loads((mod_root / "validation_config.json").read_text("utf-8"))[
            "validate_unused_scripted"
        ]
        patterns = [re.compile(p) for p in config.get("false_positive_patterns", ())]
    except OSError, ValueError, KeyError, re.error:
        return frozenset()
    if Path(relpath).name in config.get("false_positive_files", ()):
        return frozenset(names)
    listed = {
        *config.get("false_positive_names", ()),
        *config.get("pending_implementation_names", ()),
    }
    return frozenset(n for n in names if n in listed or any(p.search(n) for p in patterns))


def _walk(roots: list[Path], specs: Specs) -> Iterator[tuple[str, str]]:
    """Yield `(relpath, text)`; a path a higher-priority root has is skipped."""
    seen: set[str] = set()
    for base in roots:
        shadowed = frozenset(seen)
        for sub, suffixes in specs:
            directory = base / sub
            try:
                mode = directory.stat().st_mode
            except FileNotFoundError:
                continue
            if not stat.S_ISDIR(mode):
                continue
            for suffix in suffixes:
                paths: list[Path] = []
                pending = [directory]
                while pending:
                    with os.scandir(pending.pop()) as entries:
                        for entry in entries:
                            path = Path(entry.path)
                            if shadowed and path.relative_to(base).as_posix() in shadowed:
                                continue
                            # Explicit stat propagates classification and disappearance errors.
                            mode = entry.stat(follow_symlinks=False).st_mode
                            if stat.S_ISDIR(mode):
                                pending.append(path)
                            elif fnmatch.fnmatch(entry.name, f"*{suffix}"):
                                paths.append(path)
                for path in sorted(paths):
                    rel = path.relative_to(base).as_posix()
                    if not stat.S_ISREG(path.stat().st_mode):
                        continue
                    seen.add(rel)
                    text = read_text(path)
                    if text is None:
                        raise OSError(f"Could not read scanned file {path}; analysis is incomplete")
                    yield rel, text


def _parse(relpath: str, text: str) -> Node:
    """Parse one file, with its path in the error."""
    try:
        return parse_string(text)
    except ParseError as exc:
        raise ValueError(f"{relpath} could not be parsed: {exc}") from exc


def _slot_ideas(roots: list[Path], index: GenericTxtIndex, names: list[str]) -> frozenset[str]:
    """Names in a slot of `common/idea_tags`, which the player and the AI fill without script."""
    slots: set[str | None] = set()
    for rel, text in _walk(roots, ((_IDEA_TAGS, (".txt",)),)):
        for categories in _parse(rel, text).get_all("idea_categories"):
            for category in categories.children():
                if symbol_or_str(category.get("hidden")) != "yes":
                    slots.update(map(symbol_or_str, category.get_all("slot")))
                    slots.update(map(symbol_or_str, category.get_all("character_slot")))
    return frozenset(name for name in names if (index.resolve(name) or {}).get("category") in slots)


def _defined_texts(path: Path, relpath: str) -> list[tuple[str, int | None]]:
    """Name and line of every scripted localisation in one file."""
    text = read_text(path)
    if text is None:
        raise OSError(f"Could not read {relpath}")
    starts = line_starts(text)
    nodes = [node.get("name") for node in _parse(relpath, text).get_all("defined_text")]
    return [
        (name, node_line(node, starts))
        for node in nodes
        if node is not None and (name := symbol_or_str(node))
    ]


def _strip_inline_comment(line: str) -> str:
    """Port of upstream `shared_utils.strip_inline_comment`."""
    if "#" not in line:
        return line
    in_string = False
    for i, char in enumerate(line):
        if char == '"' and (i == 0 or line[i - 1] != "\\"):
            in_string = not in_string
        elif char == "#" and not in_string:
            return line[:i]
    return line


def _script_dirs(ours: tuple[str, ...], theirs: Iterable[str]) -> tuple[str, ...]:
    """The folders to scan: `ours`, and those of the checkout's finder that are outside them."""
    inside = tuple(f"{directory}/" for directory in ours)
    return (*ours, *(d for d in theirs if not f"{d}/".startswith(inside)))


def _word_pattern(names: frozenset[str]) -> str:
    """Match one word. A name that is more than one, such as `a-b`, matches whole."""
    odd = sorted((name for name in names if not _WORD.fullmatch(name)), key=len, reverse=True)
    return "|".join([*(rf"(?<!\w){re.escape(name)}(?!\w)" for name in odd), r"\w+"])


def _idea_scan(mod_root: Path, names: frozenset[str]) -> tuple[Specs, Search]:
    """Where ideas are used, and a search for the lines that use one of `names`."""
    finder = _load_finder(mod_root, "find_idea_references")
    patterns = [re.compile(source) for source in getattr(finder, "PATTERNS", _IDEA_PATTERNS)]
    block = getattr(finder, "IDEA_BLOCK_RE", _IDEA_BLOCK)
    meta_ref = getattr(finder, "META_REF_RE", _IDEA_META_REF)
    word = re.compile(_word_pattern(names))
    token = re.compile(rf"\btoken:({_word_pattern(names)})")

    def search(rel: str, text: str) -> Iterator[Hit]:
        token_list = rel.startswith(_TOKEN_LISTS)
        # No rule matches without one of these, and most files and lines have none.
        if not (token_list or "idea" in text or "[" in text or "token:" in text):
            return
        depth = 0
        for number, line in enumerate(text.splitlines(), 1):
            listed = token_list or depth > 0
            if not (listed or "idea" in line or "[" in line or "token:" in line):
                continue
            present = names.intersection(word.findall(line))
            prefixes = tuple(meta_ref.findall(line))
            if prefixes:
                present |= {name for name in names if name.startswith(prefixes)}
            if present and not listed:
                # Without the names, so that `X_idea = {` is not a use of `X_idea`.
                rest = word.sub(lambda m: "" if m[0] in names else m[0], line)
                if not any(pattern.search(rest) for pattern in patterns):
                    present &= set(token.findall(line))
            for name in present:
                yield name, number, line
            if depth > 0 or block.search(line):
                code = _strip_inline_comment(line)
                depth = max(depth + code.count("{") - code.count("}"), 0)

    dirs = _script_dirs(_IDEA_DIRS, getattr(finder, "SEARCH_DIRS", ()))
    return tuple((directory, (".txt",)) for directory in dirs), search


def _loc_scan(mod_root: Path, names: frozenset[str]) -> tuple[Specs, Search]:
    """Where scripted localisation is used, and a search for the lines that use `names`."""
    finder = _load_finder(mod_root, "find_scripted_loc_references")
    # In these the bare name counts, as the finder has it.
    bare_dirs = [d for d in getattr(finder, "SEARCH_DIRS", _LOC_DIRS) if d != _LOC_DIR]
    bare = tuple(f"{directory}/" for directory in bare_dirs)
    word = re.compile(_word_pattern(names))

    def search(rel: str, text: str) -> Iterator[Hit]:
        anywhere = rel.startswith(bare)
        if not anywhere and "[" not in text:
            return
        for number, line in enumerate(text.splitlines(), 1):
            if anywhere:
                part = line
            elif "[" in line:
                part = " ".join(_BRACKETED.findall(line))
            else:
                continue
            for name in names.intersection(word.findall(part)):
                yield name, number, line

    texts = ((directory, _TEXT_SUFFIXES) for directory in _script_dirs(_TEXT_DIRS, bare_dirs))
    # The localisation is last, or its bulk would fill the shared text cache before the script.
    return (*texts, (_LOC_DIR, (".yml",))), search


def _call_scan(kind: str, names: frozenset[str]) -> tuple[Specs, Search]:
    """Where scripted effects and triggers are called, and a search for calls of `names`."""
    lookup = names | {f'"{name}"' for name in names}
    # Names the `\w+` scan cannot see (a hyphen, a colon) fall back to the registry pattern.
    odd = [(name, REFERENCE_PATTERNS[kind](name)) for name in names if not _WORD.fullmatch(name)]
    specs = tuple((directory, (".txt",)) for directory in _CALL_DIRS)
    return specs, lambda _rel, text: _call_hits(text, names, lookup, odd)


def _meta_candidates(text: str, names: frozenset[str]) -> Iterator[tuple[int, str]]:
    """Names a meta template can expand to, read as `scan_meta_constructed_names` reads them."""
    if "meta_effect" not in text and "meta_trigger" not in text:
        return
    code = _SCRIPT_TOKEN_RE.sub(
        lambda m: " " * len(m[0]) if m.lastgroup == "comment" else m[0], text
    )
    lowered = [(name, name.lower()) for name in names]
    for pattern in (_META_TEMPLATE, _QUOTED_META_TEMPLATE):
        for match in pattern.finditer(code):
            parts = _META_VARIABLE.split(match[1])
            prefix, suffix = parts[0].lower(), parts[-1].lower()
            if not prefix and not suffix:
                continue
            for name, lower in lowered:
                if (
                    lower.startswith(prefix)
                    and lower.endswith(suffix)
                    and len(lower) > len(prefix) + len(suffix)
                ):
                    yield match.start(1), name


def _has_word(text: str, names: frozenset[str]) -> bool:
    """Whether any of `names` may occur in `text` as a whole word.

    A non-ASCII letter ends a word here, so `éname` also counts as `name`. Callers
    match the whole word themselves.
    """
    if not text.isascii():
        if not all(map(str.isascii, names)):
            return not names.isdisjoint(_WORD.findall(text))
        text = text.encode("ascii", "replace").decode("ascii")
    return not names.isdisjoint(text.translate(_ASCII_NON_WORDS).split())


def _call_hits(
    text: str,
    names: frozenset[str],
    lookup: frozenset[str],
    odd: list[tuple[str, re.Pattern[str]]],
) -> Iterator[Hit]:
    """Calls outside comments, and in a string only when quoted, plus tooltip and meta uses."""
    candidates: list[tuple[int, str]] = []
    # `_CALL` matches every assignment, so run it only where one of the names occurs at all.
    if _has_word(text, names):
        candidates.extend(
            (m.start(1), m[1].strip('"')) for m in _CALL.finditer(text) if m[1] in lookup
        )
        candidates.extend(
            (m.start(1), m[1]) for m in _CUSTOM_TOOLTIP.finditer(text) if m[1] in names
        )
    for name, pattern in odd:
        candidates.extend((m.start(1), name) for m in pattern.finditer(text))
    tokens = _SCRIPT_TOKEN_RE.finditer(text) if candidates else ()
    spans = [(m.start(), m.end(), m.lastgroup == "comment") for m in tokens]
    span_starts = [start for start, _, _ in spans]
    active = list(_meta_candidates(text, names))
    for pos, name in candidates:
        i = bisect_right(span_starts, pos) - 1
        if i >= 0 and pos < spans[i][1]:
            start, end, is_comment = spans[i]
            if is_comment or text[start + 1 : end - 1] != name:
                continue
        active.append((pos, name))
    if not active:
        return
    starts = line_starts(text)
    seen: set[tuple[str, int]] = set()
    for pos, name in sorted(active):
        number = pos_to_line(pos, starts)
        if (name, number) in seen:
            continue
        seen.add((name, number))
        end_of_line = starts[number] if number < len(starts) else len(text)
        yield name, number, text[starts[number - 1] : end_of_line]
