"""md-mcp server entrypoint.

Registers all tools and resources, wiring them to the lazy-built indexes and the
validator wrapper.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from dataclasses import replace
from functools import partial, wraps
from typing import Any, Callable, Optional, TypeVar, cast

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ToolError

from .analysis.diff_summary import diff_summary
from .analysis.encoding import check_encoding
from .analysis.focus_graph import focus_graph
from .analysis.focus_layout import focus_layout
from .analysis.focus_render import render_focus_tree
from .analysis.focus_slot import suggest_focus_position
from .analysis.manifest import list_country_content
from .analysis.ref_audit import check_refs
from .analysis.refs import find_references
from .analysis.unreferenced import find_unreferenced
from .analysis.vanilla_manifest import load_sprite_manifest
from .config import Settings, load
from .content_registry import INDEX_CLASSES
from .generators import (
    generate_decision,
    generate_event,
    generate_focus,
    generate_gfx_entry,
    generate_gfx_merge,
    generate_idea,
    generate_loc_stub,
    generate_missing_loc_tool,
)
from .indexes import LocalisationIndex
from .indexes.base import GenericTxtIndex
from .paradox import ParseError
from .resources import (
    decision_resource,
    event_resource,
    focus_resource,
    idea_resource,
    loc_resource,
    sprite_resource,
)
from .tools.analysis_tools import find_focuses_tool, find_indexed_tool
from .tools.changelog import changelog_preflight
from .tools.content_transforms import transform_tool
from .tools.definition_text import show_definition_tool
from .tools.equipment_variant_tools import EquipmentVariantChecker, check_equipment_variant_tool
from .tools.lint_fixers import fix_lint_tool
from .tools.linting_tools import lint_tool, review_branch_tool
from .tools.lookup_docs import lookup_docs_tool
from .tools.parser_tools import parse_file_tool, parse_string_tool
from .tools.resolver_tools import (
    resolve_ai_strategy_tool,
    resolve_character_tool,
    resolve_content_tool,
    resolve_country_tag_tool,
    resolve_decision_category_tool,
    resolve_decision_tool,
    resolve_event_tool,
    resolve_focus_tool,
    resolve_idea_tool,
    resolve_loc_tool,
    resolve_mio_tool,
    resolve_on_action_content_tool,
    resolve_scripted_effect_tool,
    resolve_scripted_gui_tool,
    resolve_scripted_trigger_tool,
    resolve_sprite_tool,
    resolve_trait_tool,
)
from .tools.standardize_tools import standardize_tool
from .tools.upstream_analysis import (
    ai_path_report_tool,
    calculate_days_tool,
    estimate_gdp_tool,
    event_load_tool,
    focus_overlap_scenarios_tool,
    focus_reward_audit_tool,
    game_log_summary_tool,
    rename_focus_ids_tool,
    run_output_tool,
    tick_audit_tool,
    tick_spot_check_tool,
)
from .tools.validation_tools import validate_list_tool, validate_tool
from .util.index_anchor import IndexAnchorError
from .util.offload import BoundedOffloader
from .util.response import enforce_budget
from .validators import ValidatorRunner

logger = logging.getLogger("md_mcp")
_IndexT = TypeVar("_IndexT", bound=GenericTxtIndex)


class _NamedPartial(partial):
    __name__: str


def _bind_tool(
    function: Callable[..., dict], *args: object, **kwargs: object
) -> Callable[..., dict]:
    """Bind server-owned state while retaining its name for MCP schema generation."""
    bound = _NamedPartial(function, *args, **kwargs)
    bound.__name__ = function.__name__
    return bound


def _generator(function: Callable[..., dict]) -> Callable[..., dict]:
    """Report a generator's input error as `{ok: false, error}` instead of a bare tool failure."""

    @wraps(function)
    def run(*args: object, **kwargs: object) -> dict:
        try:
            result = {"ok": True, **function(*args, **kwargs)}
        except ValueError as exc:
            # The message quotes the caller's input, which can be any length.
            result = {"ok": False, "error": str(exc)[:500]}
        return enforce_budget(result, heavy_keys=("txt", "loc_yml_keys"))

    return run


def _make_index(cls: type[_IndexT], settings: Settings) -> _IndexT:
    """Instantiate an index class from settings (localisation also gets `loc_langs`)."""
    kwargs: dict = {"submod_root": settings.submod_root}
    if issubclass(cls, LocalisationIndex):
        kwargs["langs"] = settings.loc_langs
    return cls(settings.mod_root, settings.cache_dir, settings.vanilla_path, **kwargs)


class MdMcpServer(MCPServer):
    """MCPServer that refuses arguments a tool does not take.

    The SDK drops unknown keys, so a misspelt `paths=` for `files=` silently ran
    the tool over the whole mod instead of failing.
    """

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        tool = next((tool for tool in await self.list_tools() if tool.name == name), None)
        if tool is not None:
            known = tool.input_schema.get("properties", {})
            unknown = sorted(set(arguments) - set(known))
            if unknown:
                names = ", ".join(repr(key) for key in unknown)
                raise ToolError(
                    f"{name} does not take {names}. Its parameters: {', '.join(known) or 'none'}."
                )
        return await super().call_tool(name, arguments, context)


def build_server(settings: Settings):
    """Construct the MCP server with all tools and resources registered.

    Returns the MCPServer instance.
    """
    mcp = MdMcpServer("md-mcp")
    blocking_tools = BoundedOffloader()
    # Embedders and tests close this pool before any subsequent fork.
    cast(Any, mcp)._md_blocking_tools = blocking_tools

    indexes = {attribute: _make_index(cls, settings) for attribute, cls in INDEX_CLASSES.items()}
    focus_index = indexes["focus_index"]
    loc_index = indexes["loc_index"]
    gfx_index = indexes["gfx_index"]
    event_index = indexes["event_index"]
    decision_index = indexes["decision_index"]
    decision_category_index = indexes["decision_category_index"]
    mio_index = indexes["mio_index"]
    ai_strategy_index = indexes["ai_strategy_index"]
    scripted_gui_index = indexes["scripted_gui_index"]
    idea_index = indexes["idea_index"]
    country_tag_index = indexes["country_tag_index"]
    character_index = indexes["character_index"]
    trait_index = indexes["trait_index"]
    scripted_effect_index = indexes["scripted_effect_index"]
    scripted_trigger_index = indexes["scripted_trigger_index"]
    on_action_index = indexes["on_action_index"]
    technology_index = indexes["technology_index"]
    dynamic_modifier_index = indexes["dynamic_modifier_index"]
    modifier_definition_index = indexes["modifier_definition_index"]
    country_history_index = indexes["country_history_index"]
    unit_history_index = indexes["unit_history_index"]
    division_template_index = unit_history_index
    oob_index = unit_history_index
    validator_runner = ValidatorRunner(
        settings.mod_root,
        mode=settings.validator_mode,
        submod_root=settings.submod_root,
    )
    # lint and validate share a ValidatorRunner with lazy module/attributor
    # caches. The offloader waits on this lock before submitting, so cancelled
    # waiters don't occupy workers; a running worker keeps it until completion.
    validator_tools_lock = asyncio.Lock()

    equipment_variant_checker = EquipmentVariantChecker(settings.mod_root)

    # Without an HOI4 install the indexes are mod-only; fall back to the mod's
    # committed vanilla_sprites manifest so vanilla-only sprites still resolve.
    vanilla_sprites = (
        None if settings.vanilla_path is not None else load_sprite_manifest(settings.mod_root)
    )

    # ---------- resolvers ----------

    @mcp.tool()
    def resolve_focus(focus_id: str) -> dict:
        """Get a focus's file, line, and parsed metadata (x, y, cost, icon, prereqs, mutex) by ID."""
        return resolve_focus_tool(focus_id, settings, focus_index)

    @mcp.tool()
    def resolve_loc(
        key: Optional[str] = None,
        lang: Optional[str] = None,
        keys: Optional[list[str]] = None,
        offset: int | float | str | None = None,
    ) -> dict:
        """Get a localisation key's value, file, and line. Falls back to English if missing in `lang`. Pass `keys` for many at once: results, missing and next_offset."""
        return resolve_loc_tool(key, settings, loc_index, lang, keys, offset)

    @mcp.tool()
    def resolve_sprite(name: str) -> dict:
        """Get a GFX sprite's .gfx file, line, and texture path by name. Falls back to the committed vanilla sprites manifest when no HOI4 install is configured."""
        return resolve_sprite_tool(name, gfx_index, vanilla_sprites)

    @mcp.tool()
    def resolve_event(event_id: str) -> dict:
        """Get an event's file, line, namespace, and the file's other declared namespaces."""
        return resolve_event_tool(event_id, event_index)

    @mcp.tool()
    def resolve_decision(decision_id: str) -> dict:
        """Get a decision's location, category, cost, timing, AI weight presence and gates."""
        return resolve_decision_tool(decision_id, decision_index)

    @mcp.tool()
    def resolve_decision_category(category_id: str) -> dict:
        """Get a decision category's location, allowed/visible gates and icon."""
        return resolve_decision_category_tool(category_id, decision_category_index)

    @mcp.tool()
    async def resolve_mio(mio_id: str, limit: int = 50, offset: int = 0) -> dict:
        """Resolve an MIO's include chain, effective gates and paged inherited trait tokens."""
        return await blocking_tools.run(resolve_mio_tool, mio_id, mio_index, limit, offset)

    @mcp.tool()
    def resolve_ai_strategy(strategy_id: str) -> dict:
        """Locate an AI strategy, its enable gate and matching country AI behavior rule."""
        return resolve_ai_strategy_tool(strategy_id, ai_strategy_index)

    @mcp.tool()
    async def resolve_scripted_gui(gui_id: str, limit: int = 50, offset: int = 0) -> dict:
        """Get a scripted GUI's context, window and paged effect/trigger bindings and calls."""
        return await blocking_tools.run(
            resolve_scripted_gui_tool,
            gui_id,
            scripted_gui_index,
            scripted_effect_index,
            scripted_trigger_index,
            limit,
            offset,
        )

    @mcp.tool()
    def resolve_idea(idea_id: str) -> dict:
        """Get an idea's file, line, category, and slot."""
        return resolve_idea_tool(idea_id, idea_index)

    @mcp.tool()
    def resolve_country_tag(tag: str) -> dict:
        """Get a country tag's country-history path, file, and line."""
        return resolve_country_tag_tool(tag, country_tag_index)

    @mcp.tool()
    def resolve_character(character_id: str) -> dict:
        """Get a character's definition file and line."""
        return resolve_character_tool(character_id, character_index)

    @mcp.tool()
    def resolve_trait(trait_id: str) -> dict:
        """Get a leader trait's definition file and line."""
        return resolve_trait_tool(trait_id, trait_index)

    @mcp.tool()
    def resolve_scripted_effect(effect_id: str) -> dict:
        """Get a scripted effect definition's file and line."""
        return resolve_scripted_effect_tool(effect_id, scripted_effect_index)

    @mcp.tool()
    def resolve_scripted_trigger(trigger_id: str) -> dict:
        """Get a scripted trigger definition's file and line."""
        return resolve_scripted_trigger_tool(trigger_id, scripted_trigger_index)

    @mcp.tool()
    def resolve_on_action(on_action_id: str) -> dict:
        """Get an on_action definition's source location."""
        return resolve_on_action_content_tool(on_action_id, on_action_index)

    @mcp.tool()
    def resolve_technology(technology_id: str) -> dict:
        """Get a technology definition's source location."""
        return resolve_content_tool(
            technology_id, technology_index, label="Technology", expected_kind="technology"
        )

    @mcp.tool()
    def resolve_dynamic_modifier(modifier_id: str) -> dict:
        """Get a dynamic modifier definition's source location."""
        return resolve_content_tool(
            modifier_id,
            dynamic_modifier_index,
            label="Dynamic modifier",
            expected_kind="dynamic_modifier",
        )

    @mcp.tool()
    def resolve_modifier_definition(modifier_id: str) -> dict:
        """Get a modifier definition's source location."""
        return resolve_content_tool(
            modifier_id,
            modifier_definition_index,
            label="Modifier definition",
            expected_kind="modifier_definition",
        )

    @mcp.tool()
    def resolve_country_history(tag: str) -> dict:
        """Get a country's history file and source location by tag."""
        return resolve_content_tool(
            tag, country_history_index, label="Country history", expected_kind="country_history"
        )

    @mcp.tool()
    def resolve_division_template(template_id: str) -> dict:
        """Get a qualified division template id (OOB filename:name) and source location."""
        return resolve_content_tool(
            template_id,
            division_template_index,
            label="Division template",
            expected_kind="division_template",
        )

    @mcp.tool()
    def resolve_oob(oob_id: str) -> dict:
        """Get an order-of-battle file by its filename stem."""
        return resolve_content_tool(oob_id, oob_index, label="OOB", expected_kind="oob")

    @mcp.tool(
        name="show_definition",
        description="Source text of one indexed definition by kind and id (focus, event, decision, idea, character, trait, scripted_effect, scripted_trigger, on_action, technology, mio, sprite, ...), with file and line range. Saves a resolve_* plus a file read. Long text pages with offset=txt_next_offset.",
    )
    async def show_definition(kind: str, id: str, offset: int | float | str | None = None) -> dict:
        return await blocking_tools.run(show_definition_tool, kind, id, settings, indexes, offset)

    # ---------- parsers ----------

    @mcp.tool()
    def parse_file(
        path: str,
        max_bytes: int = 500_000,
        top_level_only: bool = False,
    ) -> dict:
        """Parse a .txt/.gfx file under a content root. max_bytes limits the full AST; top_level_only lists names and lines even for larger files."""
        return parse_file_tool(
            path,
            settings.mod_root,
            settings.vanilla_path,
            submod_root=settings.submod_root,
            max_bytes=max_bytes,
            top_level_only=top_level_only,
        )

    @mcp.tool()
    def parse_string(text: str) -> dict:
        """Parse a snippet of paradox script to a JSON AST. Useful for validating generated blocks."""
        return parse_string_tool(text)

    # ---------- analysis ----------

    mcp.tool(
        name="find_focuses",
        description="Search the focus index by tag, prereq, mutex partner, or kind. Returns a paginated id+file+line list.",
    )(_bind_tool(find_focuses_tool, settings, focus_index))
    mcp.tool(
        name="find_country_tags",
        description="Search indexed country tags by substring with paginated id, country-file, and source details.",
    )(_bind_tool(find_indexed_tool, country_tag_index, None))
    mcp.tool(
        name="find_characters",
        description="Search indexed character definitions by substring with paginated source details.",
    )(_bind_tool(find_indexed_tool, character_index, "character"))
    mcp.tool(
        name="find_traits",
        description="Search indexed country and unit leader traits by substring with paginated source details.",
    )(_bind_tool(find_indexed_tool, trait_index, "trait"))
    mcp.tool(
        name="find_scripted_effects",
        description="Search indexed scripted effects by substring with paginated source details.",
    )(_bind_tool(find_indexed_tool, scripted_effect_index, "scripted_effect"))
    mcp.tool(
        name="find_scripted_triggers",
        description="Search indexed scripted triggers by substring with paginated source details.",
    )(_bind_tool(find_indexed_tool, scripted_trigger_index, "scripted_trigger"))
    mcp.tool(
        name="find_mios",
        description="Search MIO and template IDs by substring with paginated source details.",
    )(_bind_tool(find_indexed_tool, mio_index, "mio", limit=50))
    for tool_name, index, kind in (
        ("find_on_actions", on_action_index, "on_action"),
        ("find_technologies", technology_index, "technology"),
        ("find_dynamic_modifiers", dynamic_modifier_index, "dynamic_modifier"),
        ("find_modifier_definitions", modifier_definition_index, "modifier_definition"),
        ("find_country_histories", country_history_index, "country_history"),
        ("find_division_templates", division_template_index, "division_template"),
        ("find_oobs", oob_index, "oob"),
    ):
        mcp.tool(
            name=tool_name,
            description=f"Search indexed {kind.replace('_', ' ')} definitions with paginated source details.",
        )(_bind_tool(find_indexed_tool, index, kind))
    mcp.tool(
        name="lookup_docs",
        description=(
            "Look up effects, triggers, modifiers, .claude/docs, .claude/rules, or .claude/skills. "
            "kind=skill|skills includes references; key selects exact docs, otherwise list. "
            "content_offset/content_limit page content; continue at content_next_offset."
        ),
    )(_bind_tool(lookup_docs_tool, settings))

    @mcp.tool(name="find_references")
    def _find_references(
        kind: str,
        target: str,
        limit: int = 100,
        offset: int = 0,
        snippet_chars: int = 120,
        files_only: bool = False,
        action: Optional[str] = None,
    ) -> dict:
        """Find refs to focuses/events/decisions/ideas, tags, characters, traits, AI strategies, scripted definitions and GUIs, loc/sprites, flags or variables. Counts by_action (adds, removes, swaps, changes, checks, fires, other, mention); action= filters. files_only groups by file."""
        return find_references(
            settings.mod_root,
            kind,
            target,
            submod_root=settings.submod_root,
            limit=limit,
            offset=offset,
            snippet_chars=snippet_chars,
            files_only=files_only,
            action=action,
        )

    @mcp.tool(name="find_unreferenced")
    def _find_unreferenced(
        kind: str,
        file: str,
        limit: int = 200,
        offset: int = 0,
        include_hits: bool = False,
    ) -> dict:
        """List names defined in one mod .txt file that nothing references. kind=idea|scripted_loc|scripted_effect|scripted_trigger; limit/offset page names; include_hits adds sample references."""
        return find_unreferenced(
            settings.mod_root,
            kind,
            file,
            submod_root=settings.submod_root,
            indexes={
                "scripted_effect": scripted_effect_index,
                "scripted_trigger": scripted_trigger_index,
            },
            limit=limit,
            offset=offset,
            include_hits=include_hits,
        )

    @mcp.tool(name="list_country_content")
    def _list_country_content(
        tag: str,
        include: Optional[list] = None,
        limit_per_category: int = 100,
    ) -> dict:
        """Files/IDs owned by a country TAG. Defaults to counts-only; pass include=['focuses',...] or include=['*'] for full lists."""
        return list_country_content(
            tag,
            settings.mod_root,
            submod_root=settings.submod_root,
            focus_index=focus_index,
            event_index=event_index,
            decision_index=decision_index,
            idea_index=idea_index,
            loc_index=loc_index,
            country_tag_index=country_tag_index,
            character_index=character_index,
            trait_index=trait_index,
            scripted_effect_index=scripted_effect_index,
            scripted_trigger_index=scripted_trigger_index,
            registry_indexes=indexes,
            include=include,
            limit_per_category=limit_per_category,
        )

    # ---------- validation ----------

    mcp.tool(
        name="check_equipment_variant",
        description="Check one create_equipment_variant block against current hull slots and module categories. limit/offset page compatibility issues.",
    )(_bind_tool(check_equipment_variant_tool, equipment_variant_checker))

    @mcp.tool()
    async def validate(
        validator: Optional[str] = None,
        staged_only: bool = False,
        files: Optional[list] = None,
        strict: bool = False,
        severity_min: str = "info",
        limit: int = 500,
        counts_only: bool = False,
        delta: bool = False,
        baseline: Optional[str] = None,
    ) -> dict:
        """Run validators, or only new issues with delta=True and explicit baseline; severity_min/limit narrow output. Validators use the base mod only; missing and overlay-owned files= paths return errors."""
        return await blocking_tools.run_serialized(
            validator_tools_lock,
            validate_tool,
            settings,
            validator_runner,
            validator=validator,
            staged_only=staged_only,
            files=files,
            strict=strict,
            severity_min=severity_min,
            limit=limit,
            counts_only=counts_only,
            delta=delta,
            baseline=baseline,
        )

    @mcp.tool()
    def validate_list(
        limit: int | float | str | None = 200,
        offset: int | float | str | None = 0,
    ) -> dict:
        """List available validators (name, title) for use with `validate`, paginated by limit/offset."""
        return validate_list_tool(settings, limit=limit, offset=offset)

    @mcp.tool()
    async def lint(
        mode: str = "changed",
        files: Optional[list] = None,
        checks: Optional[list] = None,
        validators: Optional[list] = None,
        severity_min: str = "info",
        limit: int = 500,
        counts_only: bool = False,
    ) -> dict:
        """Run lint scripts plus style/brace checks for applicable script scopes. mode=changed|staged|all; checks=[...] subsets scripts; omit validators for scoped style, use [] to disable, or select ['auto'|'*'|names]; severity_min/limit/counts_only narrow output. Validators use the base mod; overlay scopes are unsupported."""
        return await blocking_tools.run_serialized(
            validator_tools_lock,
            lint_tool,
            settings.mod_root,
            submod_root=settings.submod_root,
            mode=mode,
            files=files,
            checks=checks,
            validators=validators,
            severity_min=severity_min,
            limit=limit,
            counts_only=counts_only,
            validator_runner=validator_runner,
        )

    @mcp.tool()
    async def review_branch(base: str = "main", offset: int | float | str | None = None) -> dict:
        """Run review_branch.py: UTF-8-byte-bounded diff summary of the current branch vs `base`. A long report pages: offset=0, then report_next_offset."""
        return await blocking_tools.run(
            review_branch_tool,
            settings.mod_root,
            base=base,
            offset=offset,
            submod_root=settings.submod_root,
        )

    @mcp.tool()
    def fix_lint(
        fixer: str,
        path: Optional[str] = None,
        content: Optional[str] = None,
        offset: int | float | str | None = None,
    ) -> dict:
        """Apply an upstream lint fixer in-memory: fixer=styling|loc_yaml|line_endings|log_ids|changelog|event_option_logs|cleanup_or; give content= or mod-relative path= (path required for log_ids and event_option_logs; changelog=Changelog.txt). Returns {txt, changed, fixes, summary, warnings}; txt omitted when unchanged. Long txt pages: pass offset=0, then offset=txt_next_offset until null; never write clipped txt back. loc_yaml reports had_bom; preserve it when writing .yml."""
        return fix_lint_tool(
            settings.mod_root,
            fixer=fixer,
            path=path,
            content=content,
            submod_root=settings.submod_root,
            offset=offset,
        )

    # ---------- generators (M3) — return file content as strings ----------

    mcp.tool(
        name="generate_focus",
        description="Scaffold a `focus = { ... }` block. Returns {txt, loc_yml_keys}; agent writes via Edit. Keep trees tight: siblings 2 apart on x, tiers 1 apart on y (default x=0 y=1 under relative_position_id) unless the user asks for wider.",
    )(_generator(generate_focus))
    mcp.tool(
        name="generate_event",
        description="Scaffold a country/news/state event block. Returns {txt, namespace_directive, loc_yml_keys}.",
    )(_generator(generate_event))
    mcp.tool(
        name="generate_decision",
        description="Scaffold a decision block. Goes inside an existing `<category> = { ... }`.",
    )(_generator(generate_decision))
    mcp.tool(
        name="generate_idea",
        description="Scaffold an idea block. Goes inside `ideas = { <category> = { ... } }`.",
    )(_generator(generate_idea))
    mcp.tool(
        name="generate_gfx_entry",
        description="Scaffold a `spriteType = { name = ... texturefile = ... }` entry. Goes inside `spriteTypes = { }`.",
    )(_generator(generate_gfx_entry))
    mcp.tool(
        name="generate_gfx_merge",
        description="Merge a texture dir into a .gfx file. Returns new entries plus new/changed/orphaned; never writes. Refuses a nonempty file with no closed spriteTypes root or with a stray quote. prefix must match the target file; limit/offset page the names and txt together; include_file adds the full merged file.",
    )(_bind_tool(generate_gfx_merge, settings.mod_root))
    mcp.tool(
        name="generate_loc_stub",
        description="Build a localisation YAML stub from [{key, value}, ...]. Use bom_prefix=True for new files. When not all keys fit, returns the first `returned`; pass the rest in another call.",
    )(_generator(generate_loc_stub))
    mcp.tool(
        name="generate_missing_loc",
        description="Generate missing English localisation for focus_ids/event_ids or a source file=; target_file= skips existing keys and derives BOM from target existence. Large results page: continue at next_offset, and get every page before writing.",
    )(
        _bind_tool(
            generate_missing_loc_tool,
            settings,
            focus_index,
            event_index,
            loc_index,
            decision_category_index,
        )
    )
    mcp.tool(
        name="standardize",
        description="Standardize content= with content_type=focus|event|decision|idea|mio|technology|history|localisation, or mod-relative path= (.txt or .yml). Refuses changed scripts that lose keys or cannot be parsed. Join all txt pages using offset=txt_next_offset before writing. Preserve the .yml BOM (had_bom); txt is BOM-free.",
    )(_bind_tool(standardize_tool, settings.mod_root, settings.submod_root))
    mcp.tool(
        name="transform_content",
        description="Apply an upstream content transform in memory to content= or a mod .txt path=; returns {txt, changed, summary}. Transforms: apply_ai_path_weights (mapping, tag), logging_tool (action, content_type). Long txt pages: offset=0, then txt_next_offset. Never writes files.",
    )(_bind_tool(transform_tool, settings.mod_root, settings.submod_root))

    # ---------- M3 analysis ----------

    @mcp.tool(name="tick_audit")
    async def _tick_audit(
        tag: Optional[str] = None,
        list: Optional[str] = None,
        cadence: Optional[str] = None,
        tree: bool = False,
        node_limit: int = 100,
        limit: int = 20,
        offset: int = 0,
        flamegraph: bool = False,
    ) -> dict:
        """Summarize tick work; list=hooks|events|decisions, tree for calls, flamegraph for cached HTML."""
        return await blocking_tools.run(
            tick_audit_tool,
            settings.mod_root,
            cache_dir=settings.cache_dir,
            flamegraph=flamegraph,
            tag=tag,
            list=list,
            cadence=cadence,
            tree=tree,
            node_limit=node_limit,
            limit=limit,
            offset=offset,
        )

    @mcp.tool(name="tick_spot_check")
    async def _tick_spot_check(
        files: list[str],
        scope: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        """Run tick spot checks on explicit changed files; page findings with limit/offset."""
        return await blocking_tools.run(
            tick_spot_check_tool,
            settings.mod_root,
            files,
            submod_root=settings.submod_root,
            scope=scope,
            limit=limit,
            offset=offset,
        )

    @mcp.tool(name="estimate_gdp")
    async def _estimate_gdp(tag: str) -> dict:
        """Estimate one country's starting GDP from upstream history. Requires a country tag."""
        return await blocking_tools.run(estimate_gdp_tool, settings.mod_root, tag)

    @mcp.tool(name="event_load")
    async def _event_load(
        tag: str = "USA", window: int = 45, threshold: int = 3, limit: int = 20, offset: int = 0
    ) -> dict:
        """Summarize scheduled events by year with busiest windows and flagged event details."""
        return await blocking_tools.run(
            event_load_tool, settings.mod_root, tag, window, threshold, limit, offset
        )

    @mcp.tool(name="summarize_game_log")
    async def _summarize_game_log(
        path: str,
        top: int = 15,
        limit: int = 100,
        offset: int = 0,
        countries: Optional[list[str]] = None,
        since: Optional[str] = None,
        until: Optional[str] = None,
    ) -> dict:
        """Summarize an absolute .log/.txt under the mod, HOI4 logs or uploads; filter dates/countries."""
        return await blocking_tools.run(
            game_log_summary_tool,
            settings.mod_root,
            path,
            uploads_dir=settings.uploads_dir,
            top=top,
            limit=limit,
            offset=offset,
            countries=countries,
            since=since,
            until=until,
        )

    async def _run_output(reader: str, path: str, limit: int, offset: int, **options) -> dict:
        return await blocking_tools.run(
            run_output_tool,
            settings.mod_root,
            settings.uploads_dir,
            reader,
            path,
            limit,
            offset,
            **options,
        )

    @mcp.tool(name="focus_pacing")
    async def _focus_pacing(
        path: str,
        section: str = "countries",
        gap_days: int = 90,
        max_gaps: int = 0,
        limit: int = 10,
        offset: int = 0,
    ) -> dict:
        """Page countries, gaps, completions or unattributed focus lines from an absolute game log."""
        return await _run_output(
            "focus_pacing",
            path,
            limit,
            offset,
            section=section,
            gap_days=gap_days,
            max_gaps=max_gaps,
        )

    @mcp.tool(name="content_coverage")
    async def _content_coverage(
        path: str, tag: str, section: str = "never_fired", limit: int = 10, offset: int = 0
    ) -> dict:
        """Compare a tag's content to an absolute log; page never_fired, fired, fired_not_found or namespaces."""
        return await _run_output("content_coverage", path, limit, offset, tag=tag, section=section)

    @mcp.tool(name="economy_trend")
    async def _economy_trend(
        path: str,
        section: str = "years",
        inflation_above: float = 10.0,
        months: int = 12,
        limit: int = 10,
        offset: int = 0,
    ) -> dict:
        """Page years, sustained_inflation or world quartiles from an absolute benchmark log."""
        return await _run_output(
            "economy_trend",
            path,
            limit,
            offset,
            section=section,
            inflation_above=inflation_above,
            months=months,
        )

    @mcp.tool(name="benchmark_report")
    async def _benchmark_report(
        path: str, section: str = "world", limit: int = 10, offset: int = 0
    ) -> dict:
        """Page world totals by month from an absolute game log, or grouped errors from error.log."""
        return await _run_output("benchmark_report", path, limit, offset, section=section)

    @mcp.tool(name="script_test_report")
    async def _script_test_report(
        path: str, section: str = "tests", min_runs: int = 1, limit: int = 10, offset: int = 0
    ) -> dict:
        """Page tests, failures, inconclusive or didnt_run from one absolute script test log."""
        return await _run_output(
            "script_test_report", path, limit, offset, section=section, min_runs=min_runs
        )

    @mcp.tool(name="inspect_save")
    async def _inspect_save(
        path: str, tag: str, section: str = "states", limit: int = 10, offset: int = 0
    ) -> dict:
        """Read a country's economy and page states or resources from an absolute text .hoi4 save."""
        return await _run_output("inspect_save", path, limit, offset, tag=tag, section=section)

    @mcp.tool(name="save_structure")
    async def _save_structure(path: str, limit: int = 10, offset: int = 0) -> dict:
        """Check quotes and braces and page top-level sections in an absolute text .hoi4 save."""
        return await _run_output("save_structure", path, limit, offset)

    @mcp.tool(name="save_integrity")
    async def _save_integrity(path: str, limit: int = 10, offset: int = 0) -> dict:
        """Check country blocks and state owners in an absolute text .hoi4 save and page errors."""
        return await _run_output("save_integrity", path, limit, offset)

    @mcp.tool(name="ai_path_report")
    async def _ai_path_report(
        tag: str, section: Optional[str] = None, limit: int = 15, offset: int = 0
    ) -> dict:
        """Report a country's AI path; section selects sections and limit/offset page every list."""
        return await blocking_tools.run(
            ai_path_report_tool, settings.mod_root, tag, section, limit, offset
        )

    @mcp.tool(name="focus_reward_audit")
    async def _focus_reward_audit(
        tag: str, section: str = "branches", limit: int = 10, offset: int = 0
    ) -> dict:
        """Page static focus reward ranges for a tag by branch, or section=focuses for individual rewards."""
        return await blocking_tools.run(
            focus_reward_audit_tool, settings.mod_root, tag, section, limit, offset
        )

    @mcp.tool(name="focus_overlap_scenarios")
    async def _focus_overlap_scenarios(
        file: str,
        tag: str,
        completed: Optional[list[str]] = None,
        date: Optional[str] = None,
        include_positions: bool = False,
        region: Optional[str] = None,
        adjacent: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """Read focus overlaps for a scenario; optionally restrict region, include adjacent pairs and positions."""
        return await blocking_tools.run(
            focus_overlap_scenarios_tool,
            settings.mod_root,
            file,
            tag,
            submod_root=settings.submod_root,
            completed=completed,
            date=date,
            include_positions=include_positions,
            region=region,
            adjacent=adjacent,
            limit=limit,
            offset=offset,
        )

    @mcp.tool(name="rename_focus_ids")
    async def _rename_focus_ids(
        focus_file: str,
        tag: str,
        loc_file: Optional[str] = None,
        path: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> dict:
        """Plan a read-only focus-ID rename. limit/offset page changed IDs and files together; path= returns one file's new text, paged by offset (continue at txt_next_offset)."""
        return await blocking_tools.run(
            rename_focus_ids_tool,
            settings.mod_root,
            focus_file,
            tag,
            submod_root=settings.submod_root,
            loc_file=loc_file,
            path=path,
            limit=limit,
            offset=offset,
        )

    @mcp.tool(name="calculate_days")
    def _calculate_days(year: int, month: int, day: int) -> dict:
        """Calculate days since 2000 using fixed non-leap years; validates year, month, and day."""
        return calculate_days_tool(year, month, day)

    from .tools.ci_timing_tools import validation_timing_summary_tool

    @mcp.tool(name="validation_timing_summary")
    async def _validation_timing_summary(
        content: str,
        limit: int = 20,
        offset: int = 0,
        include_steps: bool = False,
    ) -> dict:
        """Summarize supplied Actions timing exports by compatible completed runs."""
        return await blocking_tools.run(
            validation_timing_summary_tool,
            settings.mod_root,
            content,
            limit,
            offset,
            include_steps,
        )

    @mcp.tool(name="focus_graph")
    def _focus_graph(
        tag: str,
        detail: str = "summary",
        focus_ids: Optional[list] = None,
        node_limit: int = 100,
        edge_limit: int = 500,
        include_edges: bool = True,
        include_nodes: bool = True,
    ) -> dict:
        """Prereq/mutex DAG for a tag's focuses. detail=summary|ids|full|paths; paths (with focus_ids=[...], capped by node_limit) adds prereq chains with estimated days + ai_will_do. Default returns counts/roots/cycles/dangling only."""
        return focus_graph(
            tag,
            settings.mod_root,
            focus_index,
            vanilla_path=settings.vanilla_path,
            submod_root=settings.submod_root,
            detail=detail,
            focus_ids=focus_ids,
            node_limit=node_limit,
            edge_limit=edge_limit,
            include_edges=include_edges,
            include_nodes=include_nodes,
        )

    @mcp.tool(name="check_refs")
    def _check_refs(
        tag: Optional[str] = None,
        files: Optional[list] = None,
        kinds: Optional[list] = None,
        limit: int = 200,
        offset: int = 0,
        counts_only: bool = False,
    ) -> dict:
        """Audit refs in tag focus files or files=; returns unresolved IDs with file:line sites. kinds=[...] selects types including opt-in mio, ai_strategy, scripted_gui and history kinds."""
        return check_refs(
            settings.mod_root,
            focus_index=focus_index,
            event_index=event_index,
            idea_index=idea_index,
            gfx_index=gfx_index,
            loc_index=loc_index,
            decision_index=decision_index,
            country_tag_index=country_tag_index,
            character_index=character_index,
            trait_index=trait_index,
            scripted_effect_index=scripted_effect_index,
            scripted_trigger_index=scripted_trigger_index,
            registry_indexes=indexes,
            tag=tag,
            files=files,
            kinds=kinds,
            vanilla_path=settings.vanilla_path,
            submod_root=settings.submod_root,
            vanilla_sprites=vanilla_sprites,
            lang=settings.default_lang,
            limit=limit,
            offset=offset,
            counts_only=counts_only,
        )

    @mcp.tool(name="focus_layout")
    def _focus_layout(
        tag: Optional[str] = None,
        file: Optional[str] = None,
        include_positions: bool = False,
        limit: int = 300,
        offset: int = 0,
    ) -> dict:
        """Focus tree geometry for a tag or file: resolves relative_position_id chains to absolute x/y; reports collisions, broken chains, bounding box. include_positions=True adds per-focus coordinates. limit caps each list."""
        return focus_layout(
            settings.mod_root,
            focus_index,
            tag=tag,
            file=file,
            vanilla_path=settings.vanilla_path,
            submod_root=settings.submod_root,
            include_positions=include_positions,
            limit=limit,
            offset=offset,
        )

    @mcp.tool(name="suggest_focus_position")
    def _suggest_focus_position(
        parent: str,
        file: Optional[str] = None,
        count: int = 3,
        below: int = 1,
    ) -> dict:
        """Free x/y slots for a new focus `below` rows under `parent`, nearest column first, clear of focus_layout collisions and spacing warnings. Gives relative_position_id offsets and the parent's current children."""
        return suggest_focus_position(
            settings.mod_root,
            focus_index,
            parent,
            file=file,
            count=count,
            below=below,
            vanilla_path=settings.vanilla_path,
            submod_root=settings.submod_root,
        )

    @mcp.tool(name="render_focus_tree")
    async def _render_focus_tree(
        tree: Optional[str] = None,
        file: Optional[str] = None,
        tag: Optional[str] = None,
        country: Optional[str] = None,
        completed: Optional[list[str]] = None,
        date: Optional[str] = None,
        focus_ids: Optional[list[str]] = None,
        region: Optional[list[float]] = None,
        margin: int = 2,
        hide_branches: Optional[list[str]] = None,
        highlight: Optional[list[str]] = None,
        labels: str = "both",
        format: str = "png",
        scale: Optional[float] = None,
        ref: Optional[str] = None,
        limit: int = 20,
    ) -> dict:
        """Draw a focus tree like the VSCode preview to png/html under the cache dir; returns file paths (Read the png to see it). Pick tree/file/tag; country, completed, date set the offset scenario; crop with focus_ids globs or region [x0,y0,x1,y1]; hide_branches, highlight, ref=git rev for before/after."""
        return await blocking_tools.run(
            render_focus_tree,
            settings.mod_root,
            settings.cache_dir,
            focus_index,
            gfx_index,
            loc_index,
            tag=tag,
            file=file,
            tree=tree,
            country=country,
            completed=completed,
            date=date,
            focus_ids=focus_ids,
            region=region,
            margin=margin,
            hide_branches=hide_branches,
            highlight=highlight,
            labels=labels,
            format=format,
            scale=scale,
            ref=ref,
            vanilla_path=settings.vanilla_path,
            submod_root=settings.submod_root,
            limit=limit,
        )

    @mcp.tool(name="diff_summary")
    async def _diff_summary(
        base: str = "main",
        kinds: Optional[list] = None,
        with_ids: bool = True,
        limit: int = 200,
        offset: int = 0,
    ) -> dict:
        """Structured branch diff vs `base`. kinds filters by HOI4 kind; limit/offset page files (IDs are diffed for the page only); with_ids=False skips the ID diff."""
        return await blocking_tools.run(
            diff_summary,
            settings.mod_root,
            base=base,
            kinds=kinds,
            with_ids=with_ids,
            limit=limit,
            offset=offset,
            submod_root=settings.submod_root,
        )

    @mcp.tool(name="changelog_preflight")
    async def _changelog_preflight(base: str = "main", limit: int = 20, offset: int = 0) -> dict:
        """Check the branch for required changelog entries, restricted paths and a read-only --fix preview."""
        return await blocking_tools.run(
            changelog_preflight,
            settings.mod_root,
            base=base,
            submod_root=settings.submod_root,
            limit=limit,
            offset=offset,
        )

    @mcp.tool(name="check_encoding")
    def _check_encoding(
        files: Optional[list] = None,
        limit: int | float | str | None = 200,
        offset: int | float | str | None = 0,
    ) -> dict:
        """Verify BOM rules: .txt files must have no BOM, localisation/*.yml must have BOM. Violations are paginated by limit/offset."""
        return check_encoding(
            settings.mod_root,
            files=files,
            submod_root=settings.submod_root,
            limit=limit,
            offset=offset,
        )

    from .tools.attribution_tools import check_attribution_labels_tool

    @mcp.tool(name="check_attribution_labels")
    async def _check_attribution_labels(content: str, limit: int = 50, offset: int = 0) -> dict:
        """Report explicit AI attribution labels in supplied text; findings are informational only."""
        return await blocking_tools.run(
            check_attribution_labels_tool,
            settings.mod_root,
            content,
            limit,
            offset,
        )

    # ---------- resources ----------

    def _read_resource(read: Callable, ident: str, index: GenericTxtIndex) -> str:
        try:
            return read(ident, settings, index)
        except IndexAnchorError as exc:
            raise ResourceError(str(exc.args[0])) from exc
        except (ParseError, OSError) as exc:
            raise ResourceError(f"Could not read or parse '{ident}': {exc}") from exc

    @mcp.resource("md://focus/{focus_id}")
    def focus_raw(focus_id: str) -> str:
        """Raw text of the `focus = { ... }` block, preserving original formatting."""
        return _read_resource(focus_resource, focus_id, focus_index)

    @mcp.resource("md://loc/{key}")
    def loc_raw(key: str) -> str:
        """Localised value for the given key in the default language."""
        return _read_resource(loc_resource, key, loc_index)

    @mcp.resource("md://sprite/{name}")
    def sprite_raw(name: str) -> str:
        """Raw text of the `spriteType = { ... }` block for the named sprite."""
        return _read_resource(sprite_resource, name, gfx_index)

    @mcp.resource("md://event/{event_id}")
    def event_raw(event_id: str) -> str:
        """Raw text of the event block for `<namespace>.<n>`."""
        return _read_resource(event_resource, event_id, event_index)

    @mcp.resource("md://decision/{decision_id}")
    def decision_raw(decision_id: str) -> str:
        """Raw text of the decision block."""
        return _read_resource(decision_resource, decision_id, decision_index)

    @mcp.resource("md://idea/{idea_id}")
    def idea_raw(idea_id: str) -> str:
        """Raw text of the idea block."""
        return _read_resource(idea_resource, idea_id, idea_index)

    return mcp


def main() -> None:  # pragma: no cover — entry point
    parser = argparse.ArgumentParser(prog="md-mcp", description="MCP server for Millennium Dawn")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve", help="Start the MCP server (stdio transport)")
    p_serve.add_argument("--mod-root", help="Path to Millennium-Dawn checkout")
    p_serve.add_argument("--submod-root", help="Path to optional submod/worktree overlay")
    p_serve.add_argument("--verbose", "-v", action="count", default=0)

    p_doctor = sub.add_parser("doctor", help="Print resolved configuration and exit")
    p_doctor.add_argument("--mod-root", help="Path to Millennium-Dawn checkout")
    p_doctor.add_argument("--submod-root", help="Path to optional submod/worktree overlay")

    p_index = sub.add_parser("build-index", help="Build all indexes and exit")
    p_index.add_argument("--mod-root", help="Path to Millennium-Dawn checkout")
    p_index.add_argument("--submod-root", help="Path to optional submod/worktree overlay")

    args = parser.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", 0) > 1 else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    settings = load(
        getattr(args, "mod_root", None),
        getattr(args, "submod_root", None),
    )

    if args.cmd == "doctor":
        # Intentional CLI output, not debug leftovers.
        # pi-lens-ignore: python-print-statement
        print(
            f"mod_root:       {settings.mod_root}\n"
            f"submod_root:    {settings.submod_root or '(not configured)'}\n"
            f"vanilla_path:   {settings.vanilla_path or '(not detected)'}\n"
            f"cache_dir:      {settings.cache_dir}\n"
            f"validator_mode: {settings.validator_mode}\n"
            f"default_lang:   {settings.default_lang}\n"
            f"loc_langs:      {','.join(settings.loc_langs)}"
        )
        sys.exit(0)

    if args.cmd == "build-index":
        for cls in INDEX_CLASSES.values():
            idx = _make_index(cls, settings)
            key_count = idx.key_count()
            file_count = len(idx._by_file)
            # Intentional CLI output, not debug leftovers.
            # pi-lens-ignore: python-print-statement
            print(f"{cls.__name__:20s}  {key_count:7d} keys  {file_count:4d} files")
        sys.exit(0)

    if args.cmd == "serve":
        # Forking from inside the MCP stdio loop deadlocks: child workers inherit
        # the parent's stdin/stdout FDs. Force serial parsing here. Users build
        # the cache up-front via `md-mcp build-index`; the server is meant for the
        # warm path (cache hit, ≈10 ms) and never needs the process pool.
        os.environ["MD_MCP_SERIAL_PARSE"] = "1"
        # Same reason, one layer out: most mod validators fork a Pool of their
        # own, so in-process validation hangs the server outright. It stays
        # available to the CLI and to library callers, just not under mcp.run().
        if settings.validator_mode != "isolated":
            logging.warning(
                "validator_mode=%s is unsafe under the stdio server (forking "
                "validators deadlock it); using isolated for this run",
                settings.validator_mode,
            )
            settings = replace(settings, validator_mode="isolated")
        mcp = build_server(settings)
        mcp.run()
