"""Text helpers and input checks shared by the script scaffolders."""

from __future__ import annotations

import re
from typing import Optional, Union

from ..paradox import Node, ParseError, parse_string

_IDENTIFIER = re.compile(r"[A-Za-z0-9_.\-]+")

# What an effect block may hold without running anything. Same list as the mod's check.
_NOT_EFFECTS = frozenset({"name", "log", "trigger", "ai_chance"})


def indent(body: str, tabs: int) -> list[str]:
    """Indent each non-blank line of `body` by `tabs` tabs; blank lines are left as they are."""
    pad = "\t" * tabs
    return [pad + line if line.strip() else line for line in body.rstrip("\n").splitlines()]


def block(name: str, body: str, tabs: int) -> list[str]:
    """Return `name = { body }` with the braces at `tabs` tabs and the body one deeper."""
    pad = "\t" * tabs
    return [f"{pad}{name} = {{", *indent(body, tabs + 1), f"{pad}}}"]


def logged(message: str, effects: str) -> str:
    """Put a log line before `effects` when they run something. The mod rejects a log on its own."""
    if all(node.name in _NOT_EFFECTS for node in parse_string(effects).children()):
        return effects
    return f'log = "{message}"\n{effects}'


def placeholder_title(id: str, tag: Optional[str]) -> str:
    """Return the id in Title Case, without the country tag in front."""
    if tag and id.upper().startswith(f"{tag}_".upper()):
        id = id[len(tag) + 1 :]
    return id.replace("_", " ").title()


def check_identifiers(**values: Union[str, list[str], list[list[str]], None]) -> None:
    """Raise ValueError unless every given value is a plain script identifier."""
    for label, value in values.items():
        if value is None:
            continue
        items = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, list):
                check_identifiers(**{label: item})
            elif not isinstance(item, str) or not _IDENTIFIER.fullmatch(item):
                raise ValueError(
                    f"{label} must be a plain identifier (letters, digits, _ . -), got {item!r}"
                )


def check_scripts(**bodies: Optional[str]) -> None:
    """Raise ValueError unless each raw script argument parses on its own.

    The scaffolders splice these into a block, so an unbalanced brace or a
    stray `}` would end the block early or leave it open.
    """
    for label, body in bodies.items():
        if body:
            _parse(label, body)


def check_value(label: str, value: Optional[str]) -> None:
    """Raise ValueError unless `value` is one script value: a name, a string or a block."""
    if value and len(_parse(label, f"{label} = {value}").children()) != 1:
        raise ValueError(f"{label} must be one name or block, got {value!r}")


def _parse(label: str, body: object) -> Node:
    if not isinstance(body, str):
        raise ValueError(f"{label} must be script text, got {type(body).__name__}")
    try:
        return parse_string(body)
    except ParseError as exc:
        raise ValueError(f"{label} is not valid script: {exc}") from None
