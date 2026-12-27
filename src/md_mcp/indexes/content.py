"""Indexes for shared game content and country/unit history."""

from __future__ import annotations

from .base import ParsedTxtIndex
from .definitions import (
    parse_country_history_file,
    parse_dynamic_modifier_file,
    parse_modifier_definition_file,
    parse_on_action_file,
    parse_technology_file,
    parse_unit_history_file,
)


class OnActionIndex(ParsedTxtIndex):
    """On-actions by name. Several files may add to the same one."""

    cache_version = 2
    cache_name = "on_action"
    subdir = "common/on_actions"
    parser_fn = staticmethod(parse_on_action_file)
    primary_key = "id"
    track_parse_errors = True
    # On-actions are additive across files; resolve_on_action lists every source.
    warn_on_duplicates = False


class TechnologyIndex(ParsedTxtIndex):
    """Technologies by id."""

    cache_version = 2
    cache_name = "technology"
    subdir = "common/technologies"
    parser_fn = staticmethod(parse_technology_file)
    primary_key = "id"
    track_parse_errors = True


class DynamicModifierIndex(ParsedTxtIndex):
    """Dynamic modifiers by name."""

    cache_version = 2
    cache_name = "dynamic_modifier"
    subdir = "common/dynamic_modifiers"
    parser_fn = staticmethod(parse_dynamic_modifier_file)
    primary_key = "id"
    track_parse_errors = True


class ModifierDefinitionIndex(ParsedTxtIndex):
    """Custom modifiers the mod declares, by name."""

    cache_version = 2
    cache_name = "modifier_definition"
    subdir = "common/modifier_definitions"
    parser_fn = staticmethod(parse_modifier_definition_file)
    primary_key = "id"
    track_parse_errors = True


class CountryHistoryIndex(ParsedTxtIndex):
    """Country history files, by the tag their filename starts with."""

    cache_version = 3
    cache_name = "country_history"
    subdir = "history/countries"
    parser_fn = staticmethod(parse_country_history_file)
    primary_key = "tag"
    track_parse_errors = True


class UnitHistoryIndex(ParsedTxtIndex):
    """Orders of battle by file stem, and division templates by `<file stem>:<name>`."""

    cache_version = 3
    cache_name = "unit_history"
    subdir = "history/units"
    parser_fn = staticmethod(parse_unit_history_file)
    primary_key = "id"
    track_parse_errors = True


# Both query types read the same parsed files and persistent cache. These aliases
# preserve descriptive public names without building the 851-file history twice.
DivisionTemplateIndex = UnitHistoryIndex
OobIndex = UnitHistoryIndex
