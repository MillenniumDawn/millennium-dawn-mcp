"""Scoped cross-reference audit — dangling ids across focus/event/idea/sprite/loc/decision.

Walks the AST of the files in scope, extracts every outbound reference the
indexes can resolve, and reports the ones that don't resolve. This is the
"audit this file and tell me what's broken" query: validators cover some of
this mod-wide with fixed rules, but they can't be scoped to a file, and
`resolve_*` answers one id at a time.

Reference kinds and where they're harvested:

  focus     — `prerequisite`/`mutually_exclusive` members, `relative_position_id`
              outside MIO files, `has_completed_focus`, `complete_national_focus`
  event     — `country_event` / `news_event` (symbol form or `{ id = ... }` block)
  idea      — `add_ideas` / `remove_ideas` (symbol or block), `add_idea` /
              `remove_idea` / `idea` / `has_idea`. An advisor's `idea_token` counts
              as an idea
  sprite    — `icon` / `picture`: the raw name, then the names HOI4 makes of it in
              that folder (`_SPRITE_FORMS`), such as `GFX_idea_<picture>` for an idea
              and `GFX_decision_<icon>` for a decision
  loc       — `<focus_id>` and `<focus_id>_desc` for every focus defined in
              scope, plus `custom_effect_tooltip` keys
  decision  — `activate_decision`, `unlock_decision_tooltip`
  country_tag — tag fields such as `original_tag` and `change_tag`. Aliases from
              `common/country_tag_aliases` count as tags.
              `set_cosmetic_tag` takes a cosmetic-tag *name* (loc key), not a
              country tag, so it is intentionally not audited here.
  character — character fields such as `character` and `has_character`
  trait — leader-trait fields such as `add_trait` and `has_trait`, and MIO traits in
              `complete_mio_trait` and its like or placed by `relative_position_id`
  division_template — `division_template = X`. The block form creates a template

A name that script builds while the game runs (`var:x`, `tribute_idea_[ROOTTAG]`)
cannot be looked up. `counts[kind]["dynamic"]` says how many of those a kind has.

Only known direct scripted calls are counted; undefined calls are not detected.
`not_checked` lists scripted calls, country flags, and variables. If vanilla is
not configured, vanilla-defined ids may show as unresolved (`vanilla_indexed`).
The committed `vanilla_sprites` manifest resolves vanilla-only sprites without
an install (`vanilla_manifest`).

A kind whose index failed to read or parse some files is incomplete: `index_errors`
samples the failures and `counts[kind]["incomplete"]` marks its unresolved refs as
unconfirmed, since the missing definition may sit in a file the index dropped.
"""

from __future__ import annotations

import re
from functools import cache
from pathlib import Path
from typing import Any, Callable, Mapping, NamedTuple, Optional, Sequence, cast

from ..content_registry import (
    AUDIT_NODE_SETS,
    CONTENT_TYPES,
    REFERENCE_KIND_ALIASES,
    build_registry_views,
)
from ..indexes.base import collect_files
from ..indexes.mio import MioIndex
from ..paradox.nodes import Node, node_line, symbol_or_str
from ..util.line_numbers import line_starts
from ..util.pathing import roots_for
from ..util.response import enforce_budget, summarize_index_errors
from .scope import iter_scope_files
from .text_cache import read_text

_MAX_FILES = 200

_EVENT_NODES = cast(frozenset[str], AUDIT_NODE_SETS["event"])
_IDEA_BLOCK_NODES = cast(frozenset[str], AUDIT_NODE_SETS["idea_block"])
_SPRITE_NODES = cast(frozenset[str], AUDIT_NODE_SETS["sprite"])
_COUNTRY_TAG_NODES = cast(frozenset[str], AUDIT_NODE_SETS["country_tag"])
_SCOPE_KEYWORDS = cast(frozenset[str], AUDIT_NODE_SETS["scope_keywords"])
_DOTTED_SCOPE_PREFIXES = cast(tuple[str, ...], AUDIT_NODE_SETS["dotted_scope_prefixes"])
_CHARACTER_NODES = cast(frozenset[str], AUDIT_NODE_SETS["character"])
_TRAIT_NODES = cast(frozenset[str], AUDIT_NODE_SETS["trait"])
_FOCUS_DEF_NODES = cast(frozenset[str], AUDIT_NODE_SETS["focus_definitions"])
_TECHNOLOGY_NODES = cast(frozenset[str], AUDIT_NODE_SETS["technology"])
_TECHNOLOGY_CONTROL_KEYS = cast(frozenset[str], AUDIT_NODE_SETS["technology_control_keys"])
_DYNAMIC_MODIFIER_NODES = cast(frozenset[str], AUDIT_NODE_SETS["dynamic_modifier"])
_OOB_NODES = cast(frozenset[str], AUDIT_NODE_SETS["oob"])
_DIVISION_TEMPLATE_NODES = cast(frozenset[str], AUDIT_NODE_SETS["division_template"])
_MIO_TRAIT_NODES = cast(frozenset[str], AUDIT_NODE_SETS["mio_trait"])

# The sprites HOI4 looks for when it reads the name `{}`, by folder; the first folder that
# matches counts. Tactics load a texture of that name, so theirs are no sprites at all.
_SPRITE_FORMS = {
    "common/decisions/categories/": ("{}", "GFX_decision_category_{}"),
    "common/decisions/": ("{}", "GFX_{}", "GFX_decision_{}"),
    "common/units/equipment/": ("{}", "GFX_{}", "GFX_{}_medium"),
    "common/combat_tactics.txt": (),
    "": ("{}", "GFX_{}", "GFX_idea_{}"),
}
# `icon = "GFX_some_strip:2"` picks the second frame of the sprite.
_SPRITE_FRAME_RE = re.compile(r":\d+$")
# `tag = original_tag` compares with a variable. Tags have three letters.
_TAG_VARIABLE_RE = re.compile(r"(?:\w+\.)*[a-z]\w{3,}")

_SCRIPT_DIRS = ("common", "events", "history")
# Names that script makes outside the folders the indexes read: the folders to search, a word
# in every file that makes one, and the pattern around the name.
_MADE_BY_SCRIPT = {
    "division_template": (
        _SCRIPT_DIRS,
        "division_template",
        re.compile(
            r"\bdivision_template\s*=\s*\{[^{}]*?"
            r'\bname\s*=\s*(?P<name>"[^"\n]*"|[^\s{}"#=]+)'
        ),
    ),
    # `generate_character` puts its `token_base` in front of the advisor's token.
    "idea": (
        _SCRIPT_DIRS,
        "idea_token",
        re.compile(
            r'(?:\btoken_base\s*=\s*"?(?P<base>[\w.-]+)[^{}]*\badvisor\s*=\s*\{[^{}]*?)?'
            r'\bidea_token\s*=\s*"?(?P<name>[\w.-]+)'
        ),
    ),
    "country_tag": (
        ("common/country_tag_aliases",),
        "{",
        re.compile(r"^\s*(?P<name>[A-Z][A-Z0-9]{2})\s*=\s*\{", re.MULTILINE),
    ),
}


def check_refs(
    mod_root: Path,
    *,
    indexes: Mapping[str, Any],
    tag: Optional[str] = None,
    files: Optional[list[str]] = None,
    kinds: Optional[Sequence[str]] = None,
    vanilla_path: Optional[Path] = None,
    submod_root: Optional[Path] = None,
    vanilla_sprites: Optional[frozenset[str]] = None,
    lang: str = "en",
    limit: int = 200,
    offset: int = 0,
    counts_only: bool = False,
) -> dict:
    """Audit cross-references in the given scope.

    `indexes` maps each registry `index_attribute` (`focus_index`, ...) to its index.
    A selected kind whose index is absent resolves nothing.

    Scope: `files=[...]` (mod-relative paths, any script type) or `tag=` (the
    tag's prefix-matched focus files; use `files=` to audit event/decision
    files). Unresolved refs are deduped by (kind, id) with an occurrence count
    and first sites. `limit=-1` returns the full unresolved list, guarded only
    by `enforce_budget`.
    """
    if not tag and not files:
        return {"ok": False, "error": "Pass tag= or files=[...] (mod-relative paths)."}

    # Built per call so a patched CONTENT_TYPES reaches every view.
    views = build_registry_views(CONTENT_TYPES)
    default_kinds = views["audit_default_kinds"]
    valid_kinds = (
        *(
            item.name
            for item in CONTENT_TYPES
            if item.audit_default or item.audit_resolver or item.audit_symbol_nodes
        ),
        # Reused icons are common (163 groups in 05_usa.txt), so this one is opt-in.
        "duplicate_icons",
    )
    selected = list(kinds) if kinds else list(default_kinds)
    selected = [REFERENCE_KIND_ALIASES.get(kind, kind) for kind in selected]
    unknown = [k for k in selected if k not in valid_kinds]
    if unknown:
        return {"ok": False, "error": f"Unknown kind(s): {unknown}. Valid: {list(valid_kinds)}"}
    selected_set = set(selected)

    if files:
        scope_files = list(files)
    else:
        # tag is guaranteed set here: `not tag and not files` returned above.
        # pi-lens-ignore: python-assert-production
        assert tag is not None
        scope_files = indexes["focus_index"].files_for_tag(tag)

    files_truncated = len(scope_files) > _MAX_FILES
    scope_files = scope_files[:_MAX_FILES]

    gfx_index = indexes["gfx_index"]
    index_by_kind: dict[str, Any] = {
        item.name: indexes.get(item.index_attribute)
        for item in CONTENT_TYPES
        if item.index_attribute
    }
    index_by_kind["sprite"] = gfx_index
    index_errors: dict[str, dict] = {}
    for kind in sorted(selected_set):
        index = index_by_kind.get(kind)
        if index is None:
            continue
        errors = index.parse_errors()  # refreshes the index first
        if errors:
            index_errors[kind] = summarize_index_errors(errors)

    symbol_ref_nodes = [
        (item.name, frozenset(item.audit_symbol_nodes))
        for item in CONTENT_TYPES
        if item.audit_symbol_nodes and item.name in selected_set
    ]
    scripted_calls = [
        (kind, frozenset(index.list_keys()))
        for kind in ("scripted_effect", "scripted_trigger")
        if kind in selected_set and (index := index_by_kind.get(kind)) is not None
    ]

    character_scopes = {"every_character", "random_character"}
    if "character" in selected_set and index_by_kind.get("character") is not None:
        character_scopes.update(index_by_kind["character"].list_keys())

    # Collect raw references: (kind, ref, via, file, line, referrer).
    refs: list[dict] = []
    parse_errors: list[dict] = []
    focus_defs: list[dict] = []  # focus ids defined in scope, for loc coverage
    focus_icons: list[dict] = []

    files_read = 0
    for parsed in iter_scope_files(
        scope_files, mod_root, vanilla_path, parse_errors, submod_root=submod_root
    ):
        files_read += 1
        starts = line_starts(parsed.text)
        _walk(
            parsed.root,
            parsed.relpath,
            starts,
            selected_set,
            refs,
            focus_defs,
            focus_icons,
            referrer=None,
            rules=_file_rules(parsed.relpath),
            character_scopes=character_scopes,
            symbol_ref_nodes=symbol_ref_nodes,
            scripted_calls=scripted_calls,
        )
    if scope_files and not files_read:
        return enforce_budget(
            {
                "ok": False,
                "error": "None of the scope files could be read.",
                "files_scanned": 0,
                "files_truncated": files_truncated,
                "parse_errors": parse_errors,
            },
            heavy_keys=("parse_errors",),
        )

    if "loc" in selected_set:
        for fd in focus_defs:
            for key in (fd["id"], fd["id"] + "_desc"):
                refs.append(
                    {
                        "kind": "loc",
                        "ref": key,
                        "via": "focus_loc",
                        "file": fd["file"],
                        "line": fd["line"],
                        "referrer": fd["id"],
                        "lookup": "loc",
                    }
                )

    mio_index = indexes.get("mio_index")
    if (
        mio_index is not None
        and any(r["lookup"] == "mio_trait" for r in refs)
        and (errors := mio_index.parse_errors())
    ):
        index_errors.setdefault("trait", summarize_index_errors(errors))

    # Group per file, as upstream `tools/assets/duplicate_icon.py` does.
    icon_groups: dict[tuple[str, str], dict] = {}
    for entry in focus_icons:
        group = icon_groups.setdefault(
            (entry["file"], entry["icon"].casefold()), {"icon": entry["icon"], "focuses": []}
        )
        group["focuses"].append({k: entry[k] for k in ("id", "file", "line")})
    duplicate_icons = [
        icon_groups[key] for key in sorted(icon_groups) if len(icon_groups[key]["focuses"]) > 1
    ]

    vanilla_sprites_set = vanilla_sprites or frozenset()
    resolvers: dict[str, Callable[[str], bool]] = {}

    def _index_resolver(index: Any, *, localisation: bool = False) -> Callable[[str], bool]:
        if localisation:
            return lambda ref: index is not None and index.resolve(ref, lang) is not None
        return lambda ref: index is not None and index.resolve(ref) is not None

    def _field_index_resolver(index: Any, field: str) -> Callable[[str], bool]:
        return lambda ref: (
            index is not None
            and any(
                record.get(field) == ref
                for relpath in index.list_files()
                for record in index.records_for_file(relpath)
            )
        )

    for kind, attr in views["audit_resolvers"].items():
        index = indexes.get(attr)
        resolver_field = views["by_name"][kind].audit_resolver_field
        if resolver_field:
            resolvers[kind] = _field_index_resolver(index, resolver_field)
        else:
            resolvers[kind] = _index_resolver(index, localisation=kind == "loc")

    def _sprite_resolver(forms: tuple[str, ...]) -> Callable[[str], bool]:
        def known(ref: str) -> bool:
            names = [form.format(_SPRITE_FRAME_RE.sub("", ref)) for form in forms]
            return any(
                gfx_index.resolve(name) is not None or name in vanilla_sprites_set for name in names
            )

        return known

    for folder, forms in _SPRITE_FORMS.items():
        resolvers[f"sprite:{folder}"] = _sprite_resolver(forms)

    # Both are read at most once per call, and only for a name that no index has.
    @cache
    def _script_names(kind: str) -> set[str]:
        return _names_made_by_script(kind, roots_for(mod_root, vanilla_path, submod_root))

    @cache
    def _mio_traits() -> set[str]:
        return _defined_mio_traits(mio_index) if mio_index is not None else set()

    def _or_made_by_script(kind: str, indexed: Callable[[str], bool]) -> Callable[[str], bool]:
        return lambda ref: indexed(ref) or ref in _script_names(kind)

    for kind in _MADE_BY_SCRIPT:
        resolvers[kind] = _or_made_by_script(kind, resolvers[kind])
    resolvers["mio_trait"] = lambda ref: ref in _mio_traits()

    checked: dict[str, set[str]] = {k: set() for k in selected}
    dynamic: dict[str, set[str]] = {}
    unresolved_by_key: dict[tuple, dict] = {}
    resolved_cache: dict[tuple, bool] = {}

    for r in refs:
        kind, ref, lookup = r["kind"], r["ref"], r["lookup"]
        if _is_dynamic(kind, ref):
            dynamic.setdefault(kind, set()).add(ref)
            continue
        checked[kind].add(ref)
        ok = resolved_cache.get((lookup, ref))
        if ok is None:
            ok = resolvers[lookup](ref)
            resolved_cache[(lookup, ref)] = ok
        if ok:
            continue
        entry = unresolved_by_key.setdefault(
            (kind, ref), {"kind": kind, "ref": ref, "count": 0, "sites": []}
        )
        entry["count"] += 1
        if len(entry["sites"]) < 3:
            site = {"file": r["file"], "line": r["line"], "via": r["via"]}
            if r.get("referrer"):
                site["referrer"] = r["referrer"]
            entry["sites"].append(site)

    unresolved = sorted(unresolved_by_key.values(), key=lambda e: (e["kind"], e["ref"]))
    total = len(unresolved)
    offset = max(offset, 0)
    end = offset + limit if limit >= 0 else None
    sliced = [] if counts_only else unresolved[offset:end]

    result: dict = {
        "ok": True,
        "scope": {"tag": tag.upper()} if tag and not files else {"files": len(scope_files)},
        "files_scanned": files_read,
        "files_truncated": files_truncated,
        "kinds_checked": selected,
        "not_checked": list(views["not_checked"]),
        "vanilla_indexed": vanilla_path is not None,
        "vanilla_manifest": vanilla_sprites is not None,
        "counts": {
            k: {
                "checked": len(checked[k]),
                "unresolved": sum(1 for e in unresolved if e["kind"] == k),
            }
            for k in selected
        },
        "total_unresolved": total,
        "returned": len(sliced),
        "truncated": (0 if counts_only else offset) + len(sliced) < total,
    }
    for kind, names in dynamic.items():
        result["counts"][kind]["dynamic"] = len(names)
    if parse_errors:
        result["parse_errors"] = parse_errors
    if index_errors:
        result["index_errors"] = index_errors
        for kind in index_errors:
            result["counts"][kind]["incomplete"] = True
    if not counts_only:
        result["unresolved"] = sliced
    if "duplicate_icons" in selected_set:
        page = [] if counts_only else duplicate_icons[offset:end]
        result["counts"]["duplicate_icons"] = {
            "checked": len(focus_icons),
            "unresolved": len(duplicate_icons),
        }
        result["total_duplicate_icons"] = len(duplicate_icons)
        result["returned_duplicate_icons"] = len(page)
        result["duplicate_icons_truncated"] = (0 if counts_only else offset) + len(page) < len(
            duplicate_icons
        )
        if not counts_only:
            result["duplicate_icons"] = page

    output = enforce_budget(
        result, heavy_keys=("duplicate_icons", "unresolved", "parse_errors", "index_errors")
    )
    if "duplicate_icons_dropped" in output:
        output["returned_duplicate_icons"] = 0
    if "unresolved_dropped" in output:
        output.update(returned=0, truncated=True)
    return output


class _FileRules(NamedTuple):
    """What the folder of a file says about the names in it."""

    sprite_lookup: Optional[str]
    mio: bool


def _file_rules(relpath: str) -> _FileRules:
    # Callers may name the file by its absolute path.
    path = "/" + relpath.replace("\\", "/")
    folder = next(folder for folder in _SPRITE_FORMS if f"/{folder}" in path)
    return _FileRules(
        sprite_lookup=f"sprite:{folder}" if _SPRITE_FORMS[folder] else None,
        mio=f"/{MioIndex.subdir}/" in path,
    )


def _names_made_by_script(kind: str, roots: list[Path]) -> set[str]:
    """Every name of `kind` that the script files under `roots` make themselves."""
    folders, word, pattern = _MADE_BY_SCRIPT[kind]
    names: set[str] = set()
    for path in collect_files(roots, folders, "*.txt"):
        text = read_text(path)
        if text is None or word not in text:
            continue
        for match in pattern.finditer(text):
            start = match.start("name")
            if "#" not in text[text.rfind("\n", 0, start) + 1 : start]:
                base = match.groupdict().get("base")
                name = match["name"].strip('"')
                names.add(f"{base}_{name}" if base else name)
    return names


def _defined_mio_traits(mio_index: Any) -> set[str]:
    return {
        token
        for relpath in mio_index.list_files()
        for record in mio_index.records_for_file(relpath)
        for change, token in record["trait_changes"]
        if change != "remove_trait"
    }


_SCIENTIST_BLOCKS = frozenset({"scientist", "generate_scientist_character"})
_EFFECT_WRAPPERS = frozenset(
    {"if", "else_if", "else", "hidden_effect", "effect_tooltip", "while", "random", "random_list"}
)


def _walk(
    node: Node,
    relpath: str,
    starts: list[int],
    kinds: set[str],
    refs: list[dict],
    focus_defs: list[dict],
    focus_icons: list[dict],
    referrer: Optional[str],
    *,
    rules: _FileRules,
    character_scopes: set[str],
    in_character_scope: bool = False,
    symbol_ref_nodes: list[tuple[str, frozenset[str]]],
    scripted_calls: list[tuple[str, frozenset[str]]],
) -> None:
    for child in node.children():
        name = child.name
        ctx = referrer

        if name in _FOCUS_DEF_NODES:
            fid = _symbol_or_str(_child_get(child, "id"))
            if fid:
                ctx = fid
                focus_defs.append({"id": fid, "file": relpath, "line": node_line(child, starts)})
                icon_node = _child_get(child, "icon") if "duplicate_icons" in kinds else None
                icon = _symbol_or_str(icon_node)
                if icon and icon_node is not None:
                    focus_icons.append(
                        {
                            "id": fid,
                            "icon": icon,
                            "file": relpath,
                            "line": node_line(icon_node, starts),
                        }
                    )

        if mio_traits := _mio_trait_targets(child, node, rules.mio):
            if "trait" in kinds:
                refs.extend(
                    _ref("trait", ref, name or "trait", relpath, site, starts, ctx, "mio_trait")
                    for ref, site in mio_traits
                )
            continue

        if "focus" in kinds and name in ("prerequisite", "mutually_exclusive"):
            for m in child.children():
                if m.name == "focus":
                    ref = _symbol_or_str(m)
                    if ref:
                        refs.append(_ref("focus", ref, name, relpath, m, starts, ctx))

        if "mio" in kinds:
            for target in _mio_targets(child, rules.mio):
                refs.append(_ref("mio", target, name or "mio", relpath, child, starts, ctx))

        if "event" in kinds and name in _EVENT_NODES:
            ref = _symbol_or_str(child)
            if ref is None and isinstance(child.value, list):
                ref = _symbol_or_str(_child_get(child, "id"))
            if ref:
                refs.append(_ref("event", ref, name, relpath, child, starts, ctx))

        if "idea" in kinds and name in _IDEA_BLOCK_NODES:
            ref = _symbol_or_str(child)
            if ref:
                refs.append(_ref("idea", ref, name, relpath, child, starts, ctx))
            elif isinstance(child.value, list):
                for m in child.children():
                    # bare symbols inside the block parse as name-only nodes
                    if m.value is None and m.name:
                        refs.append(_ref("idea", m.name, name, relpath, m, starts, ctx))

        lookup = rules.sprite_lookup
        if "sprite" in kinds and lookup and name in _SPRITE_NODES:
            ref = _symbol_or_str(child)
            if ref is None and isinstance(child.value, list):
                for m in child.children():
                    if m.name == "value":
                        v = _symbol_or_str(m)
                        if v and not _is_texture_path(v):
                            refs.append(_ref("sprite", v, name, relpath, m, starts, ctx, lookup))
            elif ref and not _is_texture_path(ref):
                refs.append(_ref("sprite", ref, name, relpath, child, starts, ctx, lookup))

        for kind, names in symbol_ref_nodes:
            if name in names:
                ref = _symbol_or_str(child)
                if ref:
                    refs.append(_ref(kind, ref, name, relpath, child, starts, ctx))

        for kind, names in (
            ("country_tag", _COUNTRY_TAG_NODES),
            ("character", _CHARACTER_NODES),
            ("trait", _TRAIT_NODES),
            ("technology", _TECHNOLOGY_NODES),
            ("dynamic_modifier", _DYNAMIC_MODIFIER_NODES),
            ("oob", _OOB_NODES),
            ("division_template", _DIVISION_TEMPLATE_NODES),
        ):
            if kind in kinds and name in names:
                ref = _symbol_or_str(child)
                if ref is None and isinstance(child.value, list):
                    if kind == "country_tag":
                        ref = _symbol_or_str(_child_get(child, "tag")) or _symbol_or_str(
                            _child_get(child, "original_tag")
                        )
                    elif kind == "trait" and name == "traits":
                        # Scientist traits live in common/scientist_traits, outside the index.
                        if node.name in _SCIENTIST_BLOCKS:
                            continue
                        refs.extend(
                            _ref(kind, item.name.strip('"'), name, relpath, item, starts, ctx)
                            for item in child.children()
                            if item.name and item.value is None
                        )
                    # Recursion below visits nested character = and trait = sites once.
                    elif kind == "dynamic_modifier":
                        ref = _symbol_or_str(_child_get(child, "modifier"))
                    elif kind == "technology":
                        refs.extend(
                            _ref(kind, item.name, name, relpath, item, starts, ctx)
                            for item in child.children()
                            if item.name and item.name not in _TECHNOLOGY_CONTROL_KEYS
                        )
                    elif kind == "oob":
                        ref = _symbol_or_str(_child_get(child, "oob"))
                # In character scope the scalar is an ideology or yes, not a character ID.
                if name == "promote_character" and (in_character_scope or ref == "yes"):
                    continue
                if ref and (kind != "country_tag" or not _is_scope_reference(ref)):
                    refs.append(_ref(kind, ref, name, relpath, child, starts, ctx))

        for kind, defined in scripted_calls:
            if name in defined:
                # The key names the scripted definition; the value holds its arguments.
                refs.append(_ref(kind, name, name, relpath, child, starts, ctx))

        if isinstance(child.value, list):
            _walk(
                child,
                relpath,
                starts,
                kinds,
                refs,
                focus_defs,
                focus_icons,
                ctx,
                rules=rules,
                character_scopes=character_scopes,
                in_character_scope=name in character_scopes
                or (
                    in_character_scope and (name in _EFFECT_WRAPPERS or node.name == "random_list")
                ),
                symbol_ref_nodes=symbol_ref_nodes,
                scripted_calls=scripted_calls,
            )


def _ref(
    kind: str,
    ref: str,
    via: str,
    relpath: str,
    node: Node,
    starts: list[int],
    referrer: Optional[str],
    lookup: Optional[str] = None,
) -> dict:
    return {
        "kind": kind,
        "ref": ref,
        "via": via,
        "file": relpath,
        "line": node_line(node, starts),
        "referrer": referrer,
        # The resolver to ask, where a kind has more than one.
        "lookup": lookup or kind,
    }


def _mio_trait_targets(node: Node, parent: Node, in_mio_file: bool) -> list[tuple[str, Node]]:
    """The MIO traits that `node` names, each with the node to report."""
    name = node.name
    if in_mio_file and name == "traits":
        return [(item.name, item) for item in node.children() if item.name and item.value is None]
    if (
        name in _MIO_TRAIT_NODES
        or (name == "trait" and parent.name in _MIO_TRAIT_NODES)
        or (in_mio_file and name in {"relative_position_id", "remove_trait"})
    ):
        value = _symbol_or_str(node)
        return [(value, node)] if value else []
    return []


def _mio_targets(node: Node, in_mio_file: bool) -> list[str]:
    targets = []
    if node.name and node.name.startswith("mio:"):
        targets.append(node.name[4:])
    value = symbol_or_str(node)
    if value and value.startswith("mio:"):
        targets.append(value[4:])
    elif value and (
        node.name in {"has_military_industrial_organization", "is_military_industrial_organization"}
        or (node.name == "include" and in_mio_file)
    ):
        targets.append(value)
    return [ref for ref in targets if re.fullmatch(r"[\w-]+", ref) and not _is_scope_reference(ref)]


def _is_texture_path(value: str) -> bool:
    """`picture = foo.dds` in leader-creation effects is a texture file path, not a sprite id."""
    return value.lower().endswith((".dds", ".tga", ".png"))


def _is_dynamic(kind: str, ref: str) -> bool:
    """True for a name that only the running game can complete, such as `tribute_idea_[TAG]`."""
    return (
        "[" in ref
        or ref.startswith(_DOTTED_SCOPE_PREFIXES)
        or (kind == "country_tag" and _TAG_VARIABLE_RE.fullmatch(ref) is not None)
    )


def _is_scope_reference(value: str) -> bool:
    """Country scope names, scope chains, and dynamic accessors are not tag ids."""
    return (
        value in _SCOPE_KEYWORDS
        or value.startswith(_DOTTED_SCOPE_PREFIXES)
        or ("." in value and all(part.upper() in _SCOPE_KEYWORDS for part in value.split(".")))
    )


def _child_get(node: Node, name: str) -> Optional[Node]:
    for c in node.children():
        if c.name == name:
            return c
    return None


def _symbol_or_str(node: Optional[Node]) -> Optional[str]:
    return symbol_or_str(node) or None
