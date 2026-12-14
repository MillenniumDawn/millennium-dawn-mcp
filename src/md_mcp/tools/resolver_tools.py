"""Resolvers — "where is X defined?" lookups backed by the indexes.

Each resolver returns a structured record with file path, line number, and parsed
metadata where available. Returns `{ok: False, ...}` on miss so the agent can handle
the absence without exceptions.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from ..analysis.text_cache import read_text
from ..config import Settings
from ..indexes import (
    AiStrategyIndex,
    CharacterIndex,
    CountryTagIndex,
    DecisionCategoryIndex,
    DecisionIndex,
    EventIndex,
    FocusIndex,
    GenericTxtIndex,
    GfxIndex,
    IdeaIndex,
    LocalisationIndex,
    MioIndex,
    ScriptedEffectIndex,
    ScriptedGuiIndex,
    ScriptedTriggerIndex,
    TraitIndex,
)
from ..paradox.ast_cache import parse_cached
from ..paradox.schema import extract_focus_records
from ..util.index_anchor import IndexAnchorError, select_indexed_anchor
from ..util.pathing import is_under_vanilla, resolve_scope_file
from ..util.response import enforce_budget, fit_prefix, paginate, summarize_index_errors


def _miss(index: GenericTxtIndex, response: dict) -> dict:
    """Add `index_errors` to a not-found response when the index dropped files it could not read."""
    errors = index.parse_errors()
    if errors:
        response["index_errors"] = summarize_index_errors(errors)
    return response


def resolve_focus_tool(focus_id: str, settings: Settings, focus_index: FocusIndex) -> dict:
    """Get full focus definition + file/line by ID.

    Returns a record with the cached `id, file, line, kind`, plus a freshly-parsed
    detailed projection (`prerequisites`, `mutually_exclusive`, `x`, `y`, `cost`,
    `icon`, `relative_position_id`) from the file on disk.
    """
    cached = focus_index.resolve(focus_id)
    if cached is None:
        return _miss(
            focus_index, {"ok": False, "id": focus_id, "error": "Focus not found in mod or vanilla"}
        )

    indexed = {
        "ok": True,
        "id": focus_id,
        "file": cached["file"],
        "line": cached["line"],
        "kind": cached["kind"],
    }
    abs_path = resolve_scope_file(
        cached["file"], settings.mod_root, settings.vanilla_path, settings.submod_root
    )
    if abs_path is None:
        return {**indexed, "warning": "File listed in index but no longer on disk"}

    try:
        # abs_path is constrained to the configured content roots.
        # pi-lens-ignore: python-path-traversal
        text, root = parse_cached(
            abs_path,
            error_prefix=f"In file {cached['file']}:\n",
            close_blocks_at_eof=is_under_vanilla(abs_path, settings.vanilla_path),
        )
        records = extract_focus_records(root, source=text)
    except Exception as e:
        return {**indexed, "warning": f"Could not parse file for detail extraction: {e}"}

    # The index resolves duplicate ids last-write-wins, so re-anchor the freshly
    # parsed records to the line the index picked instead of taking candidates[0].
    try:
        detail = select_indexed_anchor(
            [(r["line"], r) for r in records if r["id"] == focus_id],
            line=cached.get("line"),
            kind="Focus",
            ident=focus_id,
        )
    except IndexAnchorError as e:
        return {
            "ok": False,
            "id": focus_id,
            "kind": cached["kind"],
            "file": cached["file"],
            "line": cached.get("line"),
            "error": e.args[0],
        }

    return enforce_budget(
        {
            **indexed,
            "line": detail["line"] or cached["line"],
            "parsed": {
                "x": detail["x"],
                "y": detail["y"],
                "cost": detail["cost"],
                "icon": detail["icon"],
                "prerequisites": detail["prerequisites"],
                "mutually_exclusive": detail["mutually_exclusive"],
                "relative_position_id": detail["relative_position_id"],
            },
        },
        heavy_keys=("parsed",),
    )


def resolve_loc_tool(
    key: str,
    settings: Settings,
    loc_index: LocalisationIndex,
    lang: Optional[str] = None,
) -> dict:
    """Get loc string + file/line for a key.

    Falls back to English if the key is missing in the requested language (matches
    the VSCode extension behaviour).
    """
    chosen_lang = lang or settings.default_lang
    rec = loc_index.resolve(key, chosen_lang)
    if rec is None:
        return {"ok": False, "key": key, "lang": chosen_lang, "error": "Loc key not found"}
    return {
        "ok": True,
        "key": rec["key"],
        "lang": rec["lang"],
        "value": rec["value"],
        "file": rec["file"],
        "line": rec["line"],
    }


def resolve_sprite_tool(
    name: str,
    gfx_index: GfxIndex,
    vanilla_sprites: Optional[frozenset[str]] = None,
) -> dict:
    """Get a sprite's .gfx file and texture path.

    When the sprite isn't in the indexed mod/vanilla but `vanilla_sprites` is
    given (the committed manifest, used when no `HOI4_PATH` is configured),
    fall back to manifest membership so vanilla-only sprites still resolve. The
    manifest carries names only, so that result has no file/line/texturefile.
    """
    rec = gfx_index.resolve(name)
    if rec is None and vanilla_sprites is not None and name in vanilla_sprites:
        return {
            "ok": True,
            "name": name,
            "source": "vanilla_manifest",
            "texturefile": None,
            "file": None,
            "line": None,
        }
    if rec is None:
        return _miss(
            gfx_index, {"ok": False, "name": name, "error": "Sprite not found in mod or vanilla"}
        )
    return {
        "ok": True,
        "name": rec["name"],
        "kind": rec.get("kind"),
        "texturefile": rec.get("texturefile"),
        "file": rec["file"],
        "line": rec["line"],
    }


def resolve_event_tool(event_id: str, event_index: EventIndex) -> dict:
    """Get an event's file/line + namespace context (for namespace-mismatch debugging)."""
    rec = event_index.resolve(event_id)
    if rec is None:
        return _miss(event_index, {"ok": False, "id": event_id, "error": "Event not found"})
    return enforce_budget(
        {
            "ok": True,
            "id": rec["id"],
            "kind": rec.get("kind"),
            "namespace": rec.get("namespace"),
            "file": rec["file"],
            "line": rec["line"],
            "file_namespaces": rec.get("file_namespaces", []),
        },
        heavy_keys=("file_namespaces",),
    )


def resolve_decision_tool(decision_id: str, decision_index: DecisionIndex) -> dict:
    """Get a decision's category, location and parsed fields."""
    return _resolve_parsed(decision_id, decision_index, "Decision")


def resolve_decision_category_tool(category_id: str, index: DecisionCategoryIndex) -> dict:
    return _resolve_parsed(category_id, index, "Decision category")


def _resolve_parsed(target: str, index: GenericTxtIndex, label: str) -> dict:
    rec = index.resolve(target)
    if rec is None:
        return enforce_budget(
            _miss(index, {"ok": False, "id": target, "error": f"{label} not found"})
        )
    return enforce_budget({"ok": True, **rec}, heavy_keys=("parsed",))


def _paged_details(result: dict, lists: dict[str, list], limit: int, offset: int) -> dict:
    """Page each collection independently and shrink pages together to fit MCP."""
    pages = {key: paginate(items, offset, limit) for key, items in lists.items()}
    length = max(len(page) for page, _, _ in pages.values())

    def build(size: int) -> dict:
        out = result.copy()
        for key, (page, truncated, total) in pages.items():
            out[key] = page[:size]
            out[key + "_total"] = total
            out[key + "_returned"] = len(out[key])
            out[key + "_truncated"] = truncated or size < len(page)
        return out

    return enforce_budget(fit_prefix(build(length), length, build), heavy_keys=tuple(lists))


def resolve_mio_tool(mio_id: str, index: MioIndex, limit: int = 50, offset: int = 0) -> dict:
    record = index.resolve(mio_id)
    if record is None:
        return enforce_budget(_miss(index, {"ok": False, "id": mio_id, "error": "MIO not found"}))
    result = {"ok": True, "id": mio_id, "file": record["file"], "line": record["line"]}
    chain = [record]
    seen = {mio_id}
    while target := chain[-1]["include"]:
        parent = index.resolve(target)
        if target in seen or parent is None:
            error = "MIO include cycle" if target in seen else "MIO include not found"
            result.update(ok=False, error=error, target=target)
            if parent is None:
                _miss(index, result)
            break
        chain.append(parent)
        seen.add(target)

    parents = [item["id"] for item in chain[1:]]
    result.update(
        include_chain=parents[:50],
        include_chain_total=len(parents),
        include_chain_truncated=len(parents) > 50,
    )
    if not result["ok"]:
        return enforce_budget(result, heavy_keys=("include_chain", "index_errors"))

    gates: dict[str, dict] = {}
    traits: dict[str, dict] = {}
    initial = None
    for item in reversed(chain):
        source = item["id"]
        for key in item["delete"]:
            gates.pop(key, None)
            if key == "initial_trait":
                initial = None
        for key, value in item["gates"].items():
            if value is not None:
                gates[key] = {"source": source, "summary": value}
        if item["initial_trait"]:
            initial = source
        for action, token in item["trait_changes"]:
            if action == "remove_trait":
                traits.pop(token, None)
            elif action == "override_trait":
                if token in traits:
                    traits[token]["overridden_by"] = source
            else:
                traits[token] = {"token": token, "source": source}
    result.update(gates=gates, initial_trait_source=initial)
    return _paged_details(result, {"traits": list(traits.values())}, limit, offset)


def resolve_ai_strategy_tool(strategy_id: str, index: AiStrategyIndex) -> dict:
    record = index.resolve(strategy_id)
    if record is None:
        return enforce_budget(
            _miss(index, {"ok": False, "id": strategy_id, "error": "AI strategy not found"})
        )
    tag = record["tag"] or Path(record["file"]).stem
    if not re.fullmatch(r"[A-Z][A-Z0-9]{2}", tag):
        tag = strategy_id.partition("_")[0]
    behavior = None
    rules = "common/game_rules/00_game_rules.txt"
    if re.fullmatch(r"[A-Z][A-Z0-9]{2}", tag):
        path = resolve_scope_file(rules, index.mod_root, index.vanilla_path, index.submod_root)
        text = read_text(path) if path else None
        rule = f"{tag}_ai_behavior"
        match = re.search(rf"^{rule}\s*=\s*\{{", text, re.MULTILINE) if text else None
        if text and match:
            behavior = {
                "id": rule,
                "file": rules,
                "line": text.count("\n", 0, match.start()) + 1,
                "ai_path_report": {"tag": tag},
            }
    return enforce_budget(
        {
            "ok": True,
            **record,
            "ai_behavior": behavior,
            **_also_defined_in(index, strategy_id, record),
        }
    )


def resolve_scripted_gui_tool(
    gui_id: str,
    index: ScriptedGuiIndex,
    effects: ScriptedEffectIndex,
    triggers: ScriptedTriggerIndex,
    limit: int = 50,
    offset: int = 0,
) -> dict:
    record = index.resolve(gui_id)
    if record is None:
        return enforce_budget(
            _miss(index, {"ok": False, "id": gui_id, "error": "Scripted GUI not found"})
        )
    result = {"ok": True, **record}
    calls = set(result.pop("calls"))
    lists = {key: result.pop(key) for key in ("effects", "triggers")}
    for key, definitions in (("scripted_effects", effects), ("scripted_triggers", triggers)):
        lists[key] = sorted(calls.intersection(definitions.list_keys())) if calls else []
        if calls and (errors := definitions.parse_errors()):
            result.setdefault("index_errors", {})[key] = summarize_index_errors(errors)
    return _paged_details(result, lists, limit, offset)


def resolve_idea_tool(idea_id: str, idea_index: IdeaIndex) -> dict:
    """Get an idea's file/line + category + slot."""
    rec = idea_index.resolve(idea_id)
    if rec is None:
        return _miss(idea_index, {"ok": False, "id": idea_id, "error": "Idea not found"})
    return {
        "ok": True,
        "id": rec["id"],
        "category": rec.get("category"),
        "slot": rec.get("slot"),
        "file": rec["file"],
        "line": rec["line"],
    }


def _resolve_definition(index: GenericTxtIndex, target: str, *, label: str) -> dict:
    rec = index.resolve(target)
    if rec is None:
        return _miss(index, {"ok": False, "id": target, "error": f"{label} not found"})
    return {
        "ok": True,
        "id": rec["id"],
        "name": rec["id"],
        "kind": rec.get("kind"),
        "file": rec["file"],
        "line": rec["line"],
        **{key: rec[key] for key in ("tag", "country_file") if key in rec},
        **_also_defined_in(index, target, rec),
    }


_MAX_OTHER_DEFINITIONS = 20


def _also_defined_in(index: GenericTxtIndex, target: str, winner: dict) -> dict:
    """`{"also_defined_in": [{file, line}]}` for definitions the winner shadows, else `{}`."""
    shadowed = index.duplicates().get(target)
    if not shadowed:
        return {}
    others = sorted(
        {
            (record["file"], record["line"])
            for relpath in {*shadowed, winner["file"]}
            for record in index.records_for_file(relpath)
            if record.get("id") == target
        }
        - {(winner["file"], winner["line"])}
    )
    if not others:
        return {}
    return {
        "also_defined_in": [
            {"file": file, "line": line} for file, line in others[:_MAX_OTHER_DEFINITIONS]
        ],
        "also_defined_in_total": len(others),
    }


def resolve_content_tool(
    target: str, index: GenericTxtIndex, *, label: str, expected_kind: Optional[str] = None
) -> dict:
    """Resolve a named content definition to its source location."""
    result = _resolve_definition(index, target, label=label)
    record = index.resolve(target)
    if record is not None and expected_kind and record.get("kind") != expected_kind:
        return _miss(index, {"ok": False, "id": target, "error": f"{label} not found"})
    if record is not None and "name" in record:
        result["name"] = record["name"]
    return result


def resolve_on_action_content_tool(target: str, index: GenericTxtIndex) -> dict:
    """Resolve an engine hook and include its additive definitions across files."""
    result = resolve_content_tool(target, index, label="On-action", expected_kind="on_action")
    if not result.get("ok"):
        return result
    # Additive definitions are listed in `sources` instead.
    result.pop("also_defined_in", None)
    result.pop("also_defined_in_total", None)
    files = set(index.duplicates().get(target, ()))
    files.add(result["file"])
    sources = sorted(
        (
            {"file": record["file"], "line": record["line"]}
            for relpath in files
            for record in index.records_for_file(relpath)
            if record.get("id") == target and record.get("kind") == "on_action"
        ),
        key=lambda record: (record["file"], record["line"]),
    )
    result["sources"] = sources[:100]
    result["sources_total"] = len(sources)
    result["sources_returned"] = min(len(sources), 100)
    result["sources_truncated"] = len(sources) > 100
    result = enforce_budget(result, heavy_keys=("sources",))
    if result.get("sources_dropped") is not None:
        result["sources_returned"] = 0
        result["sources_truncated"] = True
    return result


def resolve_country_tag_tool(tag: str, country_tag_index: CountryTagIndex) -> dict:
    """Get a country tag's country-history path and source location."""
    return _resolve_definition(country_tag_index, tag, label="Country tag")


def resolve_character_tool(character_id: str, character_index: CharacterIndex) -> dict:
    """Get a character definition's file and line."""
    return _resolve_definition(character_index, character_id, label="Character")


def resolve_trait_tool(trait_id: str, trait_index: TraitIndex) -> dict:
    """Get a leader trait definition's file and line."""
    return _resolve_definition(trait_index, trait_id, label="Trait")


def resolve_scripted_effect_tool(
    effect_id: str, scripted_effect_index: ScriptedEffectIndex
) -> dict:
    """Get a scripted effect definition's file and line."""
    return _resolve_definition(scripted_effect_index, effect_id, label="Scripted effect")


def resolve_scripted_trigger_tool(
    trigger_id: str, scripted_trigger_index: ScriptedTriggerIndex
) -> dict:
    """Get a scripted trigger definition's file and line."""
    return _resolve_definition(scripted_trigger_index, trigger_id, label="Scripted trigger")
