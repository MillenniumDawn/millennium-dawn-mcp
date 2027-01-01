"""Declarative inventory of content handled by the analysis tools.

Keep canonical names, index constructors and file classification together so
new indexed content has one discoverable registration point.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any

from .indexes import (
    AiStrategyIndex,
    CharacterIndex,
    CountryHistoryIndex,
    CountryTagIndex,
    DecisionCategoryIndex,
    DecisionIndex,
    DynamicModifierIndex,
    EventIndex,
    FocusIndex,
    GfxIndex,
    IdeaIndex,
    LocalisationIndex,
    MioIndex,
    ModifierDefinitionIndex,
    OnActionIndex,
    ScriptedEffectIndex,
    ScriptedGuiIndex,
    ScriptedTriggerIndex,
    TechnologyIndex,
    TraitIndex,
    UnitHistoryIndex,
)
from .paradox.schema import EVENT_KINDS


@dataclass(frozen=True)
class ContentType:
    """One kind of mod content and how each tool treats it.

    `CONTENT_TYPES` lists them; `build_registry_views` turns the fields into the
    lookups the tools read. The first type whose `path_prefixes` match a path owns it,
    so a narrower prefix must come before a broader one.
    """

    name: str
    path_prefixes: tuple[str, ...] = ()
    index_attribute: str | None = None
    manifest_categories: tuple[str, ...] = ()
    diff_extractor: str | None = None
    encoding_extensions: tuple[str, ...] = ()
    audit_default: bool = False
    audit_default_order: int = 0
    audit_symbol_nodes: tuple[str, ...] = ()
    audit_resolver: bool = False
    audit_resolver_field: str | None = None
    encoding_dirs: tuple[str, ...] = ()
    index_class: Any = None
    reference_pattern: Any = None
    reference_lead: Any = None
    reference_dirs: tuple[str, ...] = ()
    reference_extensions: tuple[str, ...] = ()
    manifest_extractor: str | None = None
    not_checked_label: str | None = None
    not_checked_order: int = 0
    encoding_order: int = 0


CONTENT_TYPES: tuple[ContentType, ...] = (
    ContentType(
        "focus",
        ("common/national_focus/",),
        "focus_index",
        ("focuses",),
        "focus",
        index_class=FocusIndex,
        audit_default=True,
        audit_default_order=0,
        audit_symbol_nodes=(
            "has_completed_focus",
            "complete_national_focus",
            "relative_position_id",
        ),
        audit_resolver=True,
        encoding_dirs=("common",),
    ),
    ContentType(
        "event",
        ("events/",),
        "event_index",
        ("events", "event_files"),
        "event",
        index_class=EventIndex,
        audit_default=True,
        audit_default_order=1,
        audit_resolver=True,
        encoding_dirs=("events",),
        encoding_order=1,
    ),
    ContentType(
        "decision_category",
        ("common/decisions/categories/",),
        "decision_category_index",
        index_class=DecisionCategoryIndex,
    ),
    ContentType(
        "decision",
        ("common/decisions/",),
        "decision_index",
        ("decisions",),
        "decision",
        index_class=DecisionIndex,
        audit_default=True,
        audit_default_order=5,
        audit_symbol_nodes=("activate_decision", "unlock_decision_tooltip"),
        audit_resolver=True,
        encoding_dirs=("common",),
    ),
    ContentType(
        "idea",
        ("common/ideas/",),
        "idea_index",
        ("ideas",),
        "idea",
        index_class=IdeaIndex,
        audit_default=True,
        audit_default_order=2,
        audit_symbol_nodes=("add_idea", "remove_idea", "idea", "has_idea"),
        audit_resolver=True,
        encoding_dirs=("common",),
    ),
    ContentType(
        "loc",
        ("localisation/",),
        "loc_index",
        ("loc_files",),
        index_class=LocalisationIndex,
        audit_default=True,
        audit_default_order=4,
        audit_symbol_nodes=("custom_effect_tooltip",),
        audit_resolver=True,
        encoding_extensions=(".yml",),
        encoding_dirs=("localisation",),
    ),
    ContentType(
        "gfx",
        ("interface/",),
        "gfx_index",
        index_class=GfxIndex,
        encoding_dirs=("interface",),
        encoding_order=3,
    ),
    ContentType(
        "country_tag",
        index_attribute="country_tag_index",
        manifest_categories=("country_tags",),
        index_class=CountryTagIndex,
        audit_default=True,
        audit_default_order=6,
        audit_resolver=True,
        encoding_dirs=("common",),
    ),
    ContentType(
        "character",
        index_attribute="character_index",
        manifest_categories=("characters", "character_files"),
        index_class=CharacterIndex,
        audit_default=True,
        audit_default_order=7,
        audit_resolver=True,
        encoding_dirs=("common",),
    ),
    ContentType(
        "trait",
        index_attribute="trait_index",
        manifest_categories=("traits", "trait_files"),
        index_class=TraitIndex,
        audit_default=True,
        audit_default_order=8,
        audit_resolver=True,
        encoding_dirs=("common",),
    ),
    ContentType(
        "scripted_effect",
        index_attribute="scripted_effect_index",
        manifest_categories=("scripted_effects", "scripted_effect_files"),
        index_class=ScriptedEffectIndex,
        audit_default=True,
        audit_default_order=9,
        audit_resolver=True,
        encoding_dirs=("common",),
        not_checked_label="scripted_effects",
        not_checked_order=2,
    ),
    ContentType(
        "scripted_trigger",
        index_attribute="scripted_trigger_index",
        manifest_categories=("scripted_triggers", "scripted_trigger_files"),
        index_class=ScriptedTriggerIndex,
        audit_default=True,
        audit_default_order=10,
        audit_resolver=True,
        encoding_dirs=("common",),
        not_checked_label="scripted_triggers",
        not_checked_order=3,
    ),
    ContentType(
        "on_action",
        ("common/on_actions/",),
        "on_action_index",
        index_class=OnActionIndex,
    ),
    ContentType(
        "technology",
        ("common/technologies/",),
        "technology_index",
        index_class=TechnologyIndex,
        audit_resolver=True,
    ),
    ContentType(
        "dynamic_modifier",
        ("common/dynamic_modifiers/",),
        "dynamic_modifier_index",
        index_class=DynamicModifierIndex,
        audit_resolver=True,
    ),
    ContentType(
        "modifier_definition",
        ("common/modifier_definitions/",),
        "modifier_definition_index",
        index_class=ModifierDefinitionIndex,
    ),
    ContentType(
        "country_history",
        index_attribute="country_history_index",
        index_class=CountryHistoryIndex,
    ),
    ContentType(
        "oob",
        index_attribute="unit_history_index",
        index_class=UnitHistoryIndex,
        audit_resolver=True,
    ),
    ContentType(
        "division_template",
        index_attribute="unit_history_index",
        index_class=UnitHistoryIndex,
        audit_resolver=True,
        audit_resolver_field="name",
    ),
    ContentType(
        "mio",
        ("common/military_industrial_organization/",),
        "mio_index",
        ("mios", "mio_files"),
        index_class=MioIndex,
        manifest_extractor="tagged_definitions",
        audit_resolver=True,
        encoding_dirs=("common",),
    ),
    ContentType(
        "ai_strategy",
        ("common/ai_strategy/",),
        "ai_strategy_index",
        ("ai_strategies", "ai_strategy_files"),
        index_class=AiStrategyIndex,
        manifest_extractor="tagged_definitions",
        audit_resolver=True,
        audit_symbol_nodes=("ai_strategy", "has_ai_strategy"),
    ),
    ContentType(
        "scripted_gui",
        ("common/scripted_guis/",),
        "scripted_gui_index",
        ("scripted_guis", "scripted_gui_files"),
        index_class=ScriptedGuiIndex,
        manifest_extractor="tagged_definitions",
        audit_resolver=True,
        audit_symbol_nodes=("scripted_gui",),
    ),
    ContentType(
        "history",
        path_prefixes=("history/",),
        manifest_categories=("history_files", "oob_files"),
        encoding_dirs=("history",),
        encoding_order=2,
    ),
    ContentType(
        "namelist",
        path_prefixes=("common/names/",),
        manifest_categories=("namelist_files",),
        encoding_dirs=("common",),
    ),
    ContentType("tools", path_prefixes=("tools/",)),
    ContentType("claude", path_prefixes=(".claude/",)),
    ContentType(
        "sprite",
        audit_default=True,
        audit_default_order=3,
        encoding_dirs=("interface",),
        encoding_order=3,
    ),
    ContentType("flag", not_checked_label="country_flags", not_checked_order=0),
    ContentType("variable", not_checked_label="variables", not_checked_order=1),
)

REFERENCE_KIND_ALIASES = {
    "tag": "country_tag",
    "scripted_effects": "scripted_effect",
    "scripted_triggers": "scripted_trigger",
}


def classify_content_path(path: str) -> str:
    """Name of the content type that owns a mod-relative path, or `other`."""
    return classify_registered_path(path, CONTENT_TYPES)


def classify_registered_path(path: str, content_types: tuple[ContentType, ...]) -> str:
    """`classify_content_path` over an explicit registry. The first matching type wins."""
    normalized = path.replace("\\", "/")
    for item in content_types:
        if any(normalized.startswith(prefix) for prefix in item.path_prefixes):
            if item.name == "gfx" and not normalized.endswith(".gfx"):
                continue
            return item.name
    return "other"


# How `find_references` finds each kind: a function that builds the pattern for one name, and
# for names that also stand without a keyword, the text that has to come before it.
def _identifier(target: str) -> str:
    # The only capture in each pattern: `_active_matches` judges this span.
    name = re.escape(target)
    return rf'(?<![\w.])("{name}"|{name})(?![\w.])'


# `UKR.treasury` uses UKR, but `UKR.1` is an event.
_NOT_NUMBERED = r"(?!\w|\.\d)"


def _bare(target: str, before: str = r"\w.", end: str = r"(?![\w.])") -> str:
    """The target as a whole word anywhere. It comes first, so `re` can jump from hit to hit."""
    name = re.escape(target)
    return rf"({name})(?<![{before}]{name}){end}"


def _assigned(keywords: str, target: str, fields: str = "") -> str:
    """`keyword = target`, and `keyword = { field = target }` when `fields` are given.

    `token:target` stores the name itself in a variable, so it counts for every kind.
    """
    value = _identifier(target)
    block = rf"|\{{\s*(?:[^{{}}]*\s)?(?:{fields})\s*=\s*{value}" if fields else ""
    return rf"\b(?:(?:{keywords})\s*=\s*(?:{value}{block})|token:{value})"


def _list_entry(keywords: str, target: str) -> str:
    """`keyword = { a b target }`: the target as a bare entry of a list."""
    return (
        rf"\b(?:{keywords})\s*=\s*\{{"
        + r'(?:\s++|#[^\n]*+|"[^"\n]*"|[^\s{}#"=]++)*?'
        + _identifier(target)
        + r"(?!\s*=)"
    )


def _pair_entry(keywords: str, target: str) -> str:
    """`keyword = { 10 = target }` and `keyword = { target = 10 }`: one side of a pair."""
    value = _identifier(target)
    return (
        rf"\b(?:{keywords})\s*=\s*\{{"
        + r'(?:[^{}#"]|#[^\n]*+|"[^"\n]*")*?'
        + rf"(?:=\s*{value}|{value}\s*=)"
    )


def _focus_pattern(target: str) -> re.Pattern:
    # `focus = X` covers prerequisite, mutually_exclusive, focus_progress and the like;
    # `target = X` is the one a tree's shortcut jumps to.
    return re.compile(
        _assigned(
            "focus|has_completed_focus|complete_national_focus|unlock_national_focus"
            "|relative_position_id|shared_focus|target|current|has_shine_effect_on_focus"
            "|activate_shine_on_focus|deactivate_shine_on_focus",
            target,
        )
        + "|"
        + _list_entry("ai_national_focuses|focuses|focus", target)
        + "|"
        + _pair_entry("focus_factors", target)
    )


def _event_pattern(target: str) -> re.Pattern:
    # `country_event = X`, `country_event = { id = X ... }`, `news_event = X`, etc.
    event_kinds = "|".join(re.escape(kind) for kind in EVENT_KINDS)
    return re.compile(
        _assigned(event_kinds, target, "id")
        + "|"
        + _assigned("on_win|on_lose|on_cancel", target)
        + "|"
        + _pair_entry("random_events", target)
    )


def _decision_pattern(target: str) -> re.Pattern:
    # `decision = X` and `mission = X` name it inside the blocks of the other effects.
    return re.compile(
        _assigned(
            "has_decision|activate_decision|remove_decision|remove_decision_on_cooldown|decision"
            "|unlock_decision_tooltip|unlock_decision_category_tooltip|decision_category"
            "|has_active_mission|activate_mission|activate_mission_tooltip|remove_mission|mission",
            target,
        )
    )


def _ai_strategy_pattern(target: str) -> re.Pattern:
    return re.compile(_assigned("ai_strategy|has_ai_strategy", target))


def _scripted_gui_pattern(target: str) -> re.Pattern:
    return re.compile(
        _assigned(
            "scripted_gui|parent_scripted_gui|send_scripted_gui|receive_scripted_gui"
            "|ai_test_parent",
            target,
        )
    )


def _idea_pattern(target: str) -> re.Pattern:
    return re.compile(
        # Match each swap operand directly so the two sites cannot consume each other.
        _assigned(
            "has_idea|add_ideas?|remove_ideas?|swap_ideas|add_timed_idea|modify_timed_idea",
            target,
            "idea|add",
        )
        + "|"
        + _assigned("show_ideas_tooltip|activate_advisor|deactivate_advisor|ignore|idea", target)
        + "|"
        + _list_entry("add_ideas|remove_ideas|ideas|ignore", target)
        + "|"
        + _pair_entry("ideas", target)
    )


def _flag_pattern(target: str) -> re.Pattern:
    # Countries, states, characters, unit leaders, MIOs, projects and the world carry flags.
    return re.compile(_assigned(r"(?:has|set|clr|modify)_[a-z_]+_flag", target, "flag"))


def _variable_pattern(target: str) -> re.Pattern:
    # Scopes stand before it (`ROOT.X`), and more can be read from it (`var:X.gdp_total`).
    # `_VARIABLE_LEAD` judges what is in front.
    return re.compile(_bare(target, before=r"\w", end=_NOT_NUMBERED))


def _loc_pattern(target: str) -> re.Pattern:
    # Both `KEY:` definitions and `[KEY]` / `$KEY$` references.
    return re.compile(_bare(target))


def _sprite_pattern(target: str) -> re.Pattern:
    return re.compile(_bare(target))


def _named_definition_pattern(target: str) -> re.Pattern:
    """Match a top-level definition or direct scripted call by name."""
    return re.compile(_bare(target) + r'"?\s*=\s*(?:\{|[^\s{}#]+)')


def _country_tag_pattern(target: str) -> re.Pattern:
    # Most uses have no keyword of their own: `UKR = { }`, `owner = UKR`, `UKR.treasury`.
    return re.compile(_bare(target, end=_NOT_NUMBERED))


def _character_pattern(target: str) -> re.Pattern:
    return re.compile(
        _assigned(
            "character|has_character|create_character|remove_character|modify_character"
            "|set_character|recruit_character|retire_character|promote_character|is_character"
            "|has_country_leader|can_be_country_leader|is_leader_visible|remove_unit_leader_role"
            "|activate_advisor|deactivate_advisor|show_unit_leaders_tooltip|scientist"
            "|override_leader_portrait",
            target,
            "character",
        )
        # The character as a scope, or its definition.
        + "|"
        + _identifier(target)
        + r"\s*=\s*\{"
    )


def _trait_pattern(target: str) -> re.Pattern:
    return re.compile(
        _assigned(
            "trait|has_trait|add_trait|remove_trait|remove_leader_trait|can_select_trait"
            "|add_country_leader_trait|remove_country_leader_trait|has_country_leader_with_trait"
            "|add_unit_leader_trait|remove_unit_leader_trait|replace_unit_leader_trait"
            "|add_timed_unit_leader_trait|add_scientist_trait|has_idea_with_trait"
            "|remove_ideas_with_trait|specialist_advisor_trait|expert_advisor_trait"
            "|genius_advisor_trait|parent|mutually_exclusive|idea",
            target,
            "trait",
        )
        + "|"
        + _assigned("swap_ruler_traits|swap_country_leader_traits", target, "add|remove")
        # Character roles and leader effects list traits as `traits = { a b }`.
        + "|"
        + _list_entry("traits|any_parent|all_parents|add_random_trait|idea", target)
        + "|"
        + _pair_entry("trait_xp_factor", target)
    )


_REFERENCE_PATTERN_BUILDERS = {
    "focus": _focus_pattern,
    "event": _event_pattern,
    "decision": _decision_pattern,
    "ai_strategy": _ai_strategy_pattern,
    "scripted_gui": _scripted_gui_pattern,
    "idea": _idea_pattern,
    "loc": _loc_pattern,
    "sprite": _sprite_pattern,
    "flag": _flag_pattern,
    "variable": _variable_pattern,
    "country_tag": _country_tag_pattern,
    "character": _character_pattern,
    "trait": _trait_pattern,
    "scripted_effect": _named_definition_pattern,
    "scripted_trigger": _named_definition_pattern,
}


# Every bare word in these files is a name that script reads as `token:X`.
TOKEN_LIST_DIR = "common/synchronized_dynamic_tokens/"


def token_list_pattern(target: str) -> re.Pattern:
    """The target as a bare word, for the files in `TOKEN_LIST_DIR`."""
    return re.compile(_bare(target))


# What stands in front of a name that is also used without a keyword. Group 1 is the
# keyword; a name that no alternative leads up to is not a reference.
_FLAT = r"(?:[^{}#]|#[^\n]*\n)*"
# These name a text, a picture or another definition, which can share a variable's name.
_NAMING_KEYS = (
    "name|title|desc|text|tooltip|localization_key|picture|icon|type|ideology|building|group|sfx"
    r"|id|focus|relative_position_id|has_completed_focus|has_idea|has_tech"
    r"|\w+_(?:text|tooltip|flag)"
)
_VARIABLE_LEAD = re.compile(
    r"\b("
    r"(?:set|has|check|clear|clamp|round|randomize|multiply|divide|modulo|add_to|subtract_from)"
    r"_(?:temp_)?variable(?:_to_random)?"
    r"|(?:add_to|remove_from|is_in|clear|resize)_(?:temp_)?array|var)\s*=\s*"
    # `= X`, `= { var = X`, and X as a key of the block: `= { X > 10`.
    rf"(?:(?:\{{(?:{_FLAT}\s)?(?:var|name|array)\s*=\s*)?"
    rf"|\{{(?:(?:{_FLAT}[^{{}}#=<>\s])?(?:\s|#[^\n]*\n)+)?)"
    r'(?:[\w:^@.]*(?:\.|var:))?"?\Z'
    # A value that is read (`factor = X`, `var:X`), an index (`array^X`, `opinion@X`), and
    # `[?X]` in a text.
    rf'|(?:(?<![\w:^@.])(?!(?:{_NAMING_KEYS})\s*=)[\w:^@.]+\s*[=<>]\s*"?|\bvar:|\[\?)'
    r"(?:[\w:^@.]*(?:[.^]|\w@|var:))?\Z"
    r"|(?:\^|\w@)\Z"
)
_COUNTRY_TAG_LEAD = re.compile(
    r"(?:\b(original_tag|tag|change_tag|set_cosmetic_tag|target_tag|original_tag_to_check"
    r"|tag_to_check)\s*=\s*(?:\{\s*(?:[^{}]*\s)?(?:tag|original_tag)\s*=\s*)?)?"
    r'"?\Z'
)
_REFERENCE_LEADS = {"variable": _VARIABLE_LEAD, "country_tag": _COUNTRY_TAG_LEAD}


# Every folder that holds script. `gfx` has tens of thousands of images, so only the
# parts of it with script are walked.
_SCRIPT_DIRS = (
    "common",
    "events",
    "gfx/army_icons",
    "gfx/interface/equipmentdesigner",
    "gfx/train_gfx_database",
    "history",
    "interface",
    "map",
    "music",
    "portraits",
    "tests",
    "tutorial",
)
_LOC_DIR = "localisation/english"

_REFERENCE_DIR_OVERRIDES = {
    # Loc keys are *defined* in localisation/, but *referenced* across all script
    # files (focus titles, event descs, tooltips, custom_effect_tooltip targets).
    "loc": (_LOC_DIR, *_SCRIPT_DIRS),
    # Texts show variables as `[?name]`.
    "variable": (*_SCRIPT_DIRS, _LOC_DIR),
}

_REFERENCE_EXTENSION_OVERRIDES = {
    "loc": (".yml", ".txt", ".gui"),
    "variable": (".txt", ".gui", ".yml"),
    "sprite": (".txt", ".gui", ".gfx"),
}

AUDIT_NODE_SETS = {
    "event": frozenset({"country_event", "news_event"}),
    "idea_block": frozenset({"add_ideas", "remove_ideas"}),
    "sprite": frozenset({"icon", "picture"}),
    "country_tag": frozenset(
        {"original_tag", "tag", "change_tag", "target_tag", "original_tag_to_check", "tag_to_check"}
    ),
    "character": frozenset(
        {
            "character",
            "has_character",
            "create_character",
            "remove_character",
            "modify_character",
            "set_character",
            "recruit_character",
            "retire_character",
            "promote_character",
            "is_character",
        }
    ),
    "trait": frozenset(
        {
            "trait",
            "has_trait",
            "add_trait",
            "remove_trait",
            "remove_leader_trait",
            "add_country_leader_trait",
            "remove_country_leader_trait",
            "has_country_leader_with_trait",
            "add_unit_leader_trait",
            "remove_unit_leader_trait",
            "traits",
        }
    ),
    "scope_keywords": frozenset({"ROOT", "FROM", "PREV", "THIS", "OWNER", "CONTROLLER"}),
    "dotted_scope_prefixes": ("var:", "event_target:"),
    "focus_definitions": frozenset({"focus", "shared_focus", "joint_focus"}),
    "technology": frozenset(
        {"has_tech", "has_technology", "research_technology", "set_technology"}
    ),
    "technology_control_keys": frozenset({"popup"}),
    "dynamic_modifier": frozenset(
        {"add_dynamic_modifier", "remove_dynamic_modifier", "has_dynamic_modifier"}
    ),
    "oob": frozenset({"set_oob", "set_air_oob", "load_oob", "oob"}),
    "division_template": frozenset({"division_template"}),
    # Each takes the trait itself or `{ trait = X }`.
    "mio_trait": frozenset(
        {
            "complete_mio_trait",
            "unlock_mio_trait_tooltip",
            "has_mio_trait",
            "is_mio_trait_available",
            "is_mio_trait_completed",
        }
    ),
}


def prepare_content_types(content_types: tuple[ContentType, ...]) -> tuple[ContentType, ...]:
    """Fill built-in reference defaults while preserving metadata on new entries."""
    return tuple(
        replace(
            item,
            reference_pattern=_REFERENCE_PATTERN_BUILDERS.get(item.name, item.reference_pattern),
            reference_lead=_REFERENCE_LEADS.get(item.name, item.reference_lead),
            reference_dirs=_REFERENCE_DIR_OVERRIDES.get(
                item.name, item.reference_dirs or _SCRIPT_DIRS
            ),
            reference_extensions=_REFERENCE_EXTENSION_OVERRIDES.get(
                item.name, item.reference_extensions or (".txt",)
            ),
        )
        for item in content_types
    )


def build_registry_views(content_types: tuple[ContentType, ...]) -> dict[str, Any]:
    """Build consumer lookups from registry entries (also used by fixtures)."""

    def encoding_dirs_for(extension: str) -> tuple[str, ...]:
        directory_order: dict[str, int] = {}
        for item in content_types:
            if item.encoding_extensions and extension not in item.encoding_extensions:
                continue
            if not item.encoding_extensions and extension != ".txt":
                continue
            for directory in item.encoding_dirs:
                directory_order[directory] = min(
                    directory_order.get(directory, item.encoding_order), item.encoding_order
                )
        return tuple(sorted(directory_order, key=lambda directory: directory_order[directory]))

    return {
        "by_name": {item.name: item for item in content_types},
        # oob and division_template share one index, built once.
        "index_classes": {
            item.index_attribute: item.index_class
            for item in content_types
            if item.index_class is not None and item.index_attribute is not None
        },
        "reference_patterns": {
            item.name: item.reference_pattern
            for item in content_types
            if item.reference_pattern is not None
        },
        "reference_leads": {
            item.name: item.reference_lead
            for item in content_types
            if item.reference_lead is not None
        },
        "reference_scan_dirs": {
            item.name: item.reference_dirs
            for item in content_types
            if item.reference_pattern is not None
        },
        "reference_extensions": {
            item.name: item.reference_extensions
            for item in content_types
            if item.reference_pattern is not None and item.reference_extensions != (".txt",)
        },
        "manifest_categories": tuple(
            category for item in content_types for category in item.manifest_categories
        ),
        "not_checked": tuple(
            item.not_checked_label
            for item in sorted(content_types, key=lambda content: content.not_checked_order)
            if item.not_checked_label is not None
        ),
        "encoding_text_dirs": encoding_dirs_for(".txt"),
        "encoding_yml_dirs": encoding_dirs_for(".yml"),
        "audit_resolvers": {
            item.name: item.index_attribute
            for item in content_types
            if item.audit_resolver and item.index_attribute is not None
        },
        "audit_default_kinds": tuple(
            item.name
            for item in sorted(content_types, key=lambda content: content.audit_default_order)
            if item.audit_default
        ),
    }


# Resolve the forward declarations above into the runtime registry once all
# builders and scan rules are available. Consumers use only this catalog.
CONTENT_TYPES = prepare_content_types(CONTENT_TYPES)
_VIEWS = build_registry_views(CONTENT_TYPES)
CONTENT_BY_NAME = _VIEWS["by_name"]
INDEX_CLASSES = _VIEWS["index_classes"]
REFERENCE_PATTERNS = _VIEWS["reference_patterns"]
REFERENCE_LEADS = _VIEWS["reference_leads"]
REFERENCE_SCAN_DIRS = _VIEWS["reference_scan_dirs"]
REFERENCE_EXTENSIONS = _VIEWS["reference_extensions"]
MANIFEST_CATEGORIES = _VIEWS["manifest_categories"]
ENCODING_TEXT_DIRS = _VIEWS["encoding_text_dirs"]
ENCODING_YML_DIRS = _VIEWS["encoding_yml_dirs"]
