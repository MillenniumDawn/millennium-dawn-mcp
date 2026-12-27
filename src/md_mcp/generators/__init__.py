"""Script and localisation generators. They return text and never write files."""

from .decision import generate_decision
from .event import generate_event
from .focus import generate_focus
from .gfx import generate_gfx_entry, generate_gfx_merge
from .idea import generate_idea
from .loc import generate_loc_stub
from .missing_loc import generate_missing_loc_tool

__all__ = [
    "generate_decision",
    "generate_event",
    "generate_focus",
    "generate_gfx_entry",
    "generate_gfx_merge",
    "generate_idea",
    "generate_loc_stub",
    "generate_missing_loc_tool",
]
