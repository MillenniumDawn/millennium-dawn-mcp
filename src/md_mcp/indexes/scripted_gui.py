"""Window bindings and potential scripted calls under scripted_gui wrappers."""

from functools import partial

from ..paradox.nodes import Node, symbol_or_str
from .base import ParsedTxtIndex
from .definitions import parse_named_blocks_file


def _gui_fields(node: Node, text: str) -> dict:
    handlers: dict[str, list[str]] = {"effects": [], "triggers": []}
    pending = []
    for section in node.children():
        if section.name in handlers:
            for binding in section.children():
                if binding.name:
                    handlers[section.name].append(binding.name)
                pending.extend(binding.children())
        else:
            pending.extend(section.children())

    # Intersect with current definition indexes at lookup, not at GUI cache build time.
    calls = set()
    while pending:
        child = pending.pop()
        if child.name and child.operator:
            calls.add(child.name)
        pending.extend(child.children())
    return {
        "context_type": symbol_or_str(node.get("context_type")),
        "window_name": symbol_or_str(node.get("window_name")),
        **handlers,
        "calls": sorted(calls),
    }


class ScriptedGuiIndex(ParsedTxtIndex):
    """Scripted GUIs by name, with their context, window and the script they may call."""

    cache_name = "scripted_gui"
    subdir = "common/scripted_guis"
    parser_fn = staticmethod(
        partial(
            parse_named_blocks_file,
            kind="scripted_gui",
            wrapper="scripted_gui",
            project=_gui_fields,
        )
    )
    track_parse_errors = True
