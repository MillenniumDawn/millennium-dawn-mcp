"""Scoped cross-reference audit — dangling ids across focus/event/idea/sprite/loc/decision.

Walks the AST of the files in scope, extracts every outbound reference the
indexes can resolve, and reports the ones that don't resolve. This is the
"audit this file and tell me what's broken" query: validators cover some of
this mod-wide with fixed rules, but they can't be scoped to a file, and
`resolve_*` answers one id at a time.

Reference kinds and where they're harvested:

  focus     — `prerequisite`/`mutually_exclusive` members, `relative_position_id`,
              `has_completed_focus`, `complete_national_focus`
  event     — `country_event` / `news_event` (symbol form or `{ id = ... }` block)
  idea      — `add_ideas` / `remove_ideas` (symbol or block), `add_idea` /
              `remove_idea` / `idea` / `has_idea`
  sprite    — `icon` / `picture` (tries the raw name, then `GFX_<name>`, then
              `GFX_idea_<name>` — HOI4 resolves idea `picture` fields as
              `GFX_idea_<picture>`)
  loc       — `<focus_id>` and `<focus_id>_desc` for every focus defined in
              scope, plus `custom_effect_tooltip` keys
  decision  — `activate_decision`, `unlock_decision_tooltip`
  country_tag — tag fields such as `original_tag` and `change_tag`.
              `set_cosmetic_tag` takes a cosmetic-tag *name* (loc key), not a
              country tag, so it is intentionally not audited here.
  character — character fields such as `character` and `has_character`
  trait — leader-trait fields such as `add_trait` and `has_trait`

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
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, cast

from ..content_registry import (
    AUDIT_NODE_SETS,
    CONTENT_TYPES,
)
from ..indexes import (
    CharacterIndex,
    CountryTagIndex,
    DecisionIndex,
    EventIndex,
    FocusIndex,
    GfxIndex,
    IdeaIndex,
    LocalisationIndex,
    ScriptedEffectIndex,
    ScriptedTriggerIndex,
    TraitIndex,
)
from ..indexes.mio import MioIndex
from ..paradox.nodes import Node, node_line, symbol_or_str
from ..util.line_numbers import line_starts
from ..util.response import enforce_budget, summarize_index_errors
from .refs import KIND_ALIASES
from .scope import iter_scope_files

# Reused icons are common (163 groups in 05_usa.txt), so this one is opt-in.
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


def check_refs(
    mod_root: Path,
    *,
    focus_index: FocusIndex,
    event_index: EventIndex,
    idea_index: IdeaIndex,
    gfx_index: GfxIndex,
    loc_index: LocalisationIndex,
    decision_index: DecisionIndex,
    country_tag_index: Optional[CountryTagIndex] = None,
    character_index: Optional[CharacterIndex] = None,
    trait_index: Optional[TraitIndex] = None,
    scripted_effect_index: Optional[ScriptedEffectIndex] = None,
    scripted_trigger_index: Optional[ScriptedTriggerIndex] = None,
    registry_indexes: Optional[dict[str, Any]] = None,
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

    Scope: `files=[...]` (mod-relative paths, any script type) or `tag=` (the
    tag's prefix-matched focus files; use `files=` to audit event/decision
    files). Unresolved refs are deduped by (kind, id) with an occurrence count
    and first sites. `limit=-1` returns the full unresolved list, guarded only
    by `enforce_budget`.
    """
    if not tag and not files:
        return {"ok": False, "error": "Pass tag= or files=[...] (mod-relative paths)."}

    default_kinds = tuple(
        item.name
        for item in sorted(CONTENT_TYPES, key=lambda content: content.audit_default_order)
        if item.audit_default
    )
    valid_kinds = (
        *(
            item.name
            for item in CONTENT_TYPES
            if item.audit_default or item.audit_resolver or item.audit_symbol_nodes
        ),
        "duplicate_icons",
    )
    selected = list(kinds) if kinds else list(default_kinds)
    selected = [KIND_ALIASES.get(kind, kind) for kind in selected]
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
        scope_files = focus_index.files_for_tag(tag)

    files_truncated = len(scope_files) > _MAX_FILES
    scope_files = scope_files[:_MAX_FILES]

    local_indexes = locals()
    indexes_by_attribute = {
        item.index_attribute: local_indexes.get(item.index_attribute)
        for item in CONTENT_TYPES
        if item.index_attribute
    }
    indexes_by_attribute.update(registry_indexes or {})
    indexes: dict[str, Any] = {
        item.name: indexes_by_attribute.get(item.index_attribute)
        for item in CONTENT_TYPES
        if item.index_attribute
    }
    indexes["sprite"] = gfx_index
    index_errors: dict[str, dict] = {}
    for kind in sorted(selected_set):
        index = indexes.get(kind)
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
        for kind, index in (
            ("scripted_effect", scripted_effect_index),
            ("scripted_trigger", scripted_trigger_index),
        )
        if kind in selected_set and index is not None
    ]

    character_scopes = {"every_character", "random_character"}
    if "character" in selected_set and indexes.get("character") is not None:
        character_scopes.update(indexes["character"].list_keys())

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
                    }
                )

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
    index_by_attribute = {
        item.index_attribute: indexes_by_attribute.get(item.index_attribute)
        for item in CONTENT_TYPES
        if item.index_attribute and item.audit_resolver
    }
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

    resolver_index_attrs = {
        item.name: item.index_attribute
        for item in CONTENT_TYPES
        if item.audit_resolver and item.index_attribute is not None
    }
    content_types_by_name = {item.name: item for item in CONTENT_TYPES}
    for kind, attr in resolver_index_attrs.items():
        index = index_by_attribute[attr]
        resolver_field = content_types_by_name[kind].audit_resolver_field
        if resolver_field:
            resolvers[kind] = _field_index_resolver(index, resolver_field)
        else:
            resolvers[kind] = _index_resolver(index, localisation=kind == "loc")
    resolvers["sprite"] = lambda ref: (
        gfx_index.resolve(ref) is not None
        or gfx_index.resolve(f"GFX_{ref}") is not None
        or gfx_index.resolve(f"GFX_idea_{ref}") is not None
        or ref in vanilla_sprites_set
        or f"GFX_{ref}" in vanilla_sprites_set
        or f"GFX_idea_{ref}" in vanilla_sprites_set
    )

    checked: dict[str, set[str]] = {k: set() for k in selected}
    unresolved_by_key: dict[tuple, dict] = {}
    resolved_cache: dict[tuple, bool] = {}

    for r in refs:
        kind, ref = r["kind"], r["ref"]
        checked[kind].add(ref)
        key = (kind, ref)
        ok = resolved_cache.get(key)
        if ok is None:
            ok = resolvers[kind](ref)
            resolved_cache[key] = ok
        if ok:
            continue
        entry = unresolved_by_key.setdefault(
            key, {"kind": kind, "ref": ref, "count": 0, "sites": []}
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
        "not_checked": [
            item.not_checked_label
            for item in sorted(CONTENT_TYPES, key=lambda content: content.not_checked_order)
            if item.not_checked_label is not None
        ],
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

        if "focus" in kinds and name in ("prerequisite", "mutually_exclusive"):
            for m in child.children():
                if m.name == "focus":
                    ref = _symbol_or_str(m)
                    if ref:
                        refs.append(_ref("focus", ref, name, relpath, m, starts, ctx))

        if "mio" in kinds:
            for target in _mio_targets(child, relpath):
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

        if "sprite" in kinds and name in _SPRITE_NODES:
            ref = _symbol_or_str(child)
            if ref is None and isinstance(child.value, list):
                for m in child.children():
                    if m.name == "value":
                        v = _symbol_or_str(m)
                        if v and not _is_texture_path(v):
                            refs.append(_ref("sprite", v, name, relpath, m, starts, ctx))
            elif ref and not _is_texture_path(ref):
                refs.append(_ref("sprite", ref, name, relpath, child, starts, ctx))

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
                    elif kind == "division_template":
                        ref = _symbol_or_str(_child_get(child, "name"))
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
) -> dict:
    return {
        "kind": kind,
        "ref": ref,
        "via": via,
        "file": relpath,
        "line": node_line(node, starts),
        "referrer": referrer,
    }


def _mio_targets(node: Node, relpath: str) -> list[str]:
    targets = []
    if node.name and node.name.startswith("mio:"):
        targets.append(node.name[4:])
    value = symbol_or_str(node)
    if value and value.startswith("mio:"):
        targets.append(value[4:])
    elif value and (
        node.name in {"has_military_industrial_organization", "is_military_industrial_organization"}
        or (node.name == "include" and relpath.replace("\\", "/").startswith(MioIndex.subdir + "/"))
    ):
        targets.append(value)
    return [ref for ref in targets if re.fullmatch(r"[\w-]+", ref) and not _is_scope_reference(ref)]


def _is_texture_path(value: str) -> bool:
    """`picture = foo.dds` in leader-creation effects is a texture file path, not a sprite id."""
    return value.lower().endswith((".dds", ".tga", ".png"))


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
