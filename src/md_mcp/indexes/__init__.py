"""Cached indexes of the mod's definitions, one per content type."""

from .ai_strategy import AiStrategyIndex
from .base import GenericTxtIndex, IndexCache, file_signature
from .character import CharacterIndex, TraitIndex
from .content import (
    CountryHistoryIndex,
    DivisionTemplateIndex,
    DynamicModifierIndex,
    ModifierDefinitionIndex,
    OnActionIndex,
    OobIndex,
    TechnologyIndex,
    UnitHistoryIndex,
)
from .country_tag import CountryTagIndex
from .decision import DecisionCategoryIndex, DecisionIndex
from .event import EventIndex
from .focus import FocusIndex
from .gfx import GfxIndex
from .idea import IdeaIndex
from .localisation import LocalisationIndex
from .mio import MioIndex
from .scripted_effect import ScriptedEffectIndex
from .scripted_gui import ScriptedGuiIndex
from .scripted_trigger import ScriptedTriggerIndex

__all__ = [
    "AiStrategyIndex",
    "CharacterIndex",
    "CountryHistoryIndex",
    "CountryTagIndex",
    "DecisionCategoryIndex",
    "DecisionIndex",
    "DivisionTemplateIndex",
    "DynamicModifierIndex",
    "EventIndex",
    "FocusIndex",
    "GenericTxtIndex",
    "GfxIndex",
    "IdeaIndex",
    "IndexCache",
    "LocalisationIndex",
    "MioIndex",
    "ModifierDefinitionIndex",
    "OnActionIndex",
    "OobIndex",
    "ScriptedEffectIndex",
    "ScriptedGuiIndex",
    "ScriptedTriggerIndex",
    "TechnologyIndex",
    "TraitIndex",
    "UnitHistoryIndex",
    "file_signature",
]
