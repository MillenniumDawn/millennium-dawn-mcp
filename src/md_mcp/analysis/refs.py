"""Find-all-references: reverse lookup of every reference to an ID.

Implemented as a regex grep over every folder with script, plus the English localisation
for kinds that texts use. Patterns are anchored to word boundaries and, where possible,
to the keyword that introduces the reference (e.g. `has_idea = X`).

This is the kind of question the agent currently has to answer with shell `grep` —
calling a dedicated tool returns structured matches and prevents accidentally matching
strings inside comments or unrelated identifiers.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from ..content_registry import (
    REFERENCE_EXTENSIONS,
    REFERENCE_KIND_ALIASES,
    REFERENCE_LEADS,
    REFERENCE_PATTERNS,
    REFERENCE_SCAN_DIRS,
    TOKEN_LIST_DIR,
    token_list_pattern,
)
from ..util.line_numbers import line_and_column, line_starts
from ..util.pathing import roots_for
from ..util.response import enforce_budget, fit_prefix
from .text_cache import read_text

Kind = str


_PATTERNS = REFERENCE_PATTERNS
_SCAN_DIRS = REFERENCE_SCAN_DIRS
_EXTENSIONS = REFERENCE_EXTENSIONS
_LEADS = REFERENCE_LEADS
# How far to look back from a name for the keyword that introduces it.
_LEAD_CHARS = 300


def find_references(
    mod_root: Path,
    kind: Kind,
    target: str,
    *,
    vanilla_path: Optional[Path] = None,
    include_vanilla: bool = False,
    submod_root: Optional[Path] = None,
    limit: int = 100,
    offset: int = 0,
    snippet_chars: int = 120,
    files_only: bool = False,
    prefilter: bool = True,
    action: Optional[str] = None,
) -> dict:
    """Return every match of `target` in the files relevant to its reference kind.

    `files_only=True` collapses results to a unique file list with hit counts,
    which is far smaller than a full match list for hot loc keys or sprites.
    `offset` + `limit` paginate the match list. The scan still runs to
    completion so `total` is accurate; only the returned slice is bounded.
    A file whose relative path exists in a higher-priority root (submod, then
    mod, then vanilla) is hidden and not scanned.

    File contents come from a stat-keyed in-process cache (`text_cache`), and
    files that do not contain `target` as a literal substring skip the regex.
    That is exact, not a heuristic: every pattern in `_PATTERNS` embeds
    `re.escape(target)` as a mandatory literal (no IGNORECASE, and no optional
    or alternation branch that omits it), so a file lacking the raw target
    cannot match. `prefilter=False` disables the shortcut (equivalence tests).

    Each match is labelled with what the referring line does to the target
    (`ACTIONS`), counted in `by_action` and `by_keyword` over every scanned
    match. `action` keeps only the matches with that label.
    """
    canonical = REFERENCE_KIND_ALIASES.get(kind, kind)
    if canonical not in _PATTERNS:
        return {
            "ok": False,
            "error": (
                f"Unknown kind '{kind}'. "
                f"Use one of: {sorted([*_PATTERNS, *REFERENCE_KIND_ALIASES])}"
            ),
        }

    if action is not None and action not in ACTIONS:
        return {
            "ok": False,
            "error": f"Unknown action {action!r:.100}. Use one of: {', '.join(ACTIONS)}",
        }

    limit, offset = max(0, limit), max(0, offset)
    pattern = _PATTERNS[canonical](target)
    in_token_list = token_list_pattern(target)
    lead = _LEADS.get(canonical)
    exts = _EXTENSIONS.get(canonical, (".txt",))
    scan_dirs = _SCAN_DIRS[canonical]

    roots = roots_for(mod_root, vanilla_path if include_vanilla else None, submod_root)

    matches: list[dict] = []
    file_hits: dict[str, int] = {}
    by_action: dict[str, int] = {}
    by_keyword: dict[str, int] = {}
    # Hard scan cap — protects against pathological short loc-key matches that
    # have hundreds of thousands of hits across the whole mod.
    scan_cap = max(limit + offset, 100) * 50 if not files_only else 100_000

    scan_truncated = False
    seen: set[str] = set()  # relative paths owned by a higher-priority root
    for base in roots:
        if scan_truncated:
            break
        shadowed = frozenset(seen)
        for sub in scan_dirs:
            if scan_truncated:
                break
            d = base / sub
            if not d.is_dir():
                continue
            for ext in exts:
                if scan_truncated:
                    break
                # Sorted, so that a page is the same on every system.
                for rel, path in sorted(
                    (path.relative_to(base).as_posix(), path) for path in d.rglob(f"*{ext}")
                ):
                    if scan_truncated:
                        break
                    if not path.is_file():
                        continue
                    seen.add(rel)
                    if rel in shadowed:
                        continue
                    text = read_text(path)  # BOM already stripped at cache-fill time
                    if text is None:
                        continue
                    if prefilter and target not in text:
                        continue

                    loc_yaml = ext == ".yml"
                    starts: Optional[list[int]] = None
                    for m in _active_matches(
                        in_token_list if rel.startswith(TOKEN_LIST_DIR) else pattern,
                        text,
                        target,
                        loc_yaml=loc_yaml,
                        variable=canonical == "variable",
                    ):
                        pos, keyword = m.start(), _keyword(m)
                        if lead is not None:
                            found = lead.search(text, max(0, pos - _LEAD_CHARS), pos)
                            if found is None:
                                continue
                            keyword = found.group(1)
                            if keyword is not None:
                                pos = found.start(1)
                        if canonical == "event" and _defines_event(rel, text, m.start()):
                            keyword = None
                        label = _action(keyword)
                        if canonical == "idea" and _inside_swap(text, m.start()):
                            label = "swaps"
                        by_action[label] = by_action.get(label, 0) + 1
                        if keyword is not None:
                            by_keyword[keyword] = by_keyword.get(keyword, 0) + 1
                        if action is not None and label != action:
                            continue
                        if files_only:
                            file_hits[rel] = file_hits.get(rel, 0) + 1
                            continue
                        if starts is None:
                            starts = line_starts(text)
                        # A multiline block's opening line often doesn't name the target.
                        if keyword is not None and m.lastindex:
                            site = m.start(m.lastindex)
                            if text.find("\n", pos, site) != -1:
                                pos = site
                        line, col = line_and_column(pos, starts)
                        snippet = _line_at(text, pos).strip()[:snippet_chars]
                        matches.append(
                            {
                                "file": rel,
                                "line": line,
                                "col": col,
                                "snippet": snippet,
                                "action": label,
                            }
                        )
                        if len(matches) >= scan_cap:
                            scan_truncated = True
                            break

    counts: dict[str, Any] = {
        "by_action": dict(sorted(by_action.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_keyword": dict(sorted(by_keyword.items(), key=lambda kv: (-kv[1], kv[0]))),
    }
    if action is not None:
        counts["action"] = action

    if files_only:
        files_list = [
            {"file": f, "hits": n}
            for f, n in sorted(file_hits.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        total = len(files_list)
        files_page_items = files_list[offset : offset + limit]

        def files_page(n: int) -> dict:
            return {
                "ok": True,
                "kind": kind,
                "target": target,
                "mode": "files_only",
                "total_files": total,
                "files_returned": n,
                "truncated": offset + n < total,
                "scan_truncated": scan_truncated,
                **counts,
                "files": files_page_items[:n],
            }

        count = len(files_page_items)
        return enforce_budget(
            fit_prefix(files_page(count), count, files_page), heavy_keys=("files",)
        )

    total = len(matches)
    sliced = matches[offset : offset + limit]

    def page(n: int) -> dict:
        return {
            "ok": True,
            "kind": kind,
            "target": target,
            "total": total,
            "returned": n,
            "truncated": offset + n < total,
            "scan_truncated": scan_truncated,
            **counts,
            "matches": sliced[:n],
        }

    fitted = fit_prefix(page(len(sliced)), len(sliced), page)
    if sliced and not fitted["matches"]:
        # A long first line must not trap the caller at the same offset.
        first = sliced[0]
        snippet = first["snippet"]

        def clipped(n: int) -> dict:
            match = {**first, "snippet": snippet[:n], "snippet_truncated": True}
            return {**page(1), "matches": [match], "size_truncated": True}

        fitted = fit_prefix(clipped(len(snippet)), len(snippet), clipped)
    return enforce_budget(fitted)


# What a referring line does to its target, judged from the keyword before it.
ACTIONS = ("adds", "removes", "swaps", "changes", "checks", "fires", "other", "mention")
# `focus = X` sits in prerequisite and mutually_exclusive blocks;
# `traits = { X }` lists a character's traits.
_CHECK_KEYWORDS = frozenset(
    {"tag", "original_tag", "original_tag_to_check", "tag_to_check", "focus"}
)
_ADD_KEYWORDS = frozenset({"traits"})
# Arithmetic on a variable, and an array that gains or loses an element.
_CHANGE_RE = re.compile(
    r"(?:add_to|subtract_from|multiply|divide|modulo|clamp|round|randomize|remove_from|resize)"
    r"_(?:temp_)?(?:variable|array)"
)
_FIRE_RE = re.compile(r"\w+_event|random_events|on_(?:win|lose|cancel)")
_ACTION_PREFIXES = (
    ("swap_", "swaps"),
    ("remove_", "removes"),
    ("clr_", "removes"),
    ("clear_", "removes"),
    ("retire_", "removes"),
    ("deactivate_", "removes"),
    ("has_", "checks"),
    ("is_", "checks"),
    ("check_", "checks"),
    ("can_", "checks"),
    ("modify_", "changes"),
    ("add_", "adds"),
    ("set_", "adds"),
    ("create_", "adds"),
    ("activate_", "adds"),
    ("unlock_", "adds"),
    ("complete_", "adds"),
    ("recruit_", "adds"),
    ("promote_", "adds"),
    ("change_", "adds"),
)
_KEYWORD_RE = re.compile(r"[A-Za-z_]\w*")


def _keyword(match: re.Match) -> Optional[str]:
    """The keyword that introduces the reference, or None when the match is the bare id."""
    if match.lastindex and match.start(match.lastindex) == match.start():
        return None
    found = _KEYWORD_RE.match(match.group(0))
    return found.group(0) if found else None


def _defines_event(rel: str, text: str, pos: int) -> bool:
    """True for an unindented event block in `events/`: the definition, not a call that fires it."""
    return rel.startswith("events/") and text[pos - 1 : pos] in ("", "\n")


_SWAP_OPEN_RE = re.compile(r"\bswap_ideas\s*=\s*\{[^{}]*\Z")


def _inside_swap(text: str, pos: int) -> bool:
    """True when `pos` sits directly inside a `swap_ideas = { ... }` block."""
    return _SWAP_OPEN_RE.search(text, max(0, pos - 400), pos) is not None


def _action(keyword: Optional[str]) -> str:
    if keyword is None:
        return "mention"
    if _CHANGE_RE.fullmatch(keyword):
        return "changes"
    if keyword in _CHECK_KEYWORDS:
        return "checks"
    if keyword in _ADD_KEYWORDS:
        return "adds"
    if _FIRE_RE.fullmatch(keyword):
        return "fires"
    for prefix, label in _ACTION_PREFIXES:
        if keyword.startswith(prefix):
            return label
    return "other"


# A comment or a string. Without groups, `re` can skip straight to the next `#` or quote.
SCRIPT_TOKEN_RE = re.compile(r'\#.*|"[^"\\]*(?:\\.[^"\\]*)*"')
# HOI4 reads a loc value from the first quote to the last quote on its line.
_LOC_TOKEN_RE = re.compile(r'\#.*|"[^\n]*"')
# `[?name]`, `[?ROOT.name]`, `[?array^name]`: a text that shows a variable.
_SHOWN_VARIABLE_RE = re.compile(r"\[\?(?:[\w:^@.]*(?:[.^]|var:))?\Z")


def _active_matches(
    pattern: re.Pattern,
    text: str,
    target: str,
    *,
    loc_yaml: bool = False,
    variable: bool = False,
):
    """Yield matches whose keyword is code and whose target is code or a quoted value.

    Comments and strings between the keyword and the target do not count.
    """
    tokens = (_LOC_TOKEN_RE if loc_yaml else SCRIPT_TOKEN_RE).finditer(text)
    token = next(tokens, None)

    def token_at(pos: int) -> Optional[re.Match]:
        nonlocal token
        while token is not None and token.end() <= pos:
            token = next(tokens, None)
        return token if token is not None and token.start() <= pos else None

    for match in pattern.finditer(text):
        start, end = match.span(match.lastindex or 0)
        if start > match.start() and token_at(match.start()) is not None:
            continue
        found = token_at(start)
        if found is None:
            yield match
            continue
        if text[found.start()] == "#":
            continue
        content = text[found.start() + 1 : found.end() - 1]
        in_variable_text = variable and (
            _SHOWN_VARIABLE_RE.search(text, max(0, start - _LEAD_CHARS), start) is not None
            or ("." not in target and re.fullmatch(rf"[A-Za-z_]\w*\.{re.escape(target)}", content))
        )
        loc_marker = loc_yaml and (text[start - 1 : start], text[end : end + 1]) in (
            ("$", "$"),
            ("[", "]"),
        )
        if content == target or in_variable_text or loc_marker:
            yield match


def _line_at(text: str, pos: int) -> str:
    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)
    if end == -1:
        end = len(text)
    return text[start:end]
