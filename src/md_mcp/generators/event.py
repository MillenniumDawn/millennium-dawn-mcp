"""Event scaffolder.

Generates a `country_event` / `news_event` / `state_event` block with the canonical
property order, plus matching loc keys (`ID.t`, `ID.d`, and `ID.<a|b|c|...>` per
option). The namespace declaration is also returned so the agent can prepend it
to the events file if missing.
"""

from __future__ import annotations

import re
from typing import Optional

from ..paradox.schema import EVENT_KINDS
from ..util.response import enforce_budget
from ._blocks import block, check_identifiers, check_scripts, indent, logged

_OPTION_FIELDS = ("name", "label", "ai_chance", "effects")
_NUMBER = re.compile(r"-?\d+(\.\d+)?")


def generate_event(
    *,
    namespace: str,
    number: int,
    kind: str = "country_event",
    is_triggered_only: bool = True,
    fire_only_once: bool = False,
    picture: Optional[str] = None,
    trigger: Optional[str] = None,
    immediate: Optional[str] = None,
    options: Optional[list[dict]] = None,
    title: Optional[str] = None,
    description: Optional[str] = None,
) -> dict:
    """Scaffold one event block.

    Args:
      namespace          — file's `add_namespace = X` value (e.g. `Afghanistan`)
      number             — integer suffix (e.g. 3 → `Afghanistan.3`)
      kind               — `country_event`, `news_event`, `state_event`,
                           `unit_leader_event`, `operative_leader_event`
      is_triggered_only  — adds `is_triggered_only = yes`, so only a script can fire the event
      fire_only_once     — adds `fire_only_once = yes`
      picture            — sprite id. A full `GFX_...` id is kept as is; a bare suffix
                           gets `GFX_` prepended. If omitted, the mod's own picture for
                           missing art: `GFX_placeholder_news` or `GFX_placeholder_events`
      trigger            — raw paradox-script content for `trigger = { ... }`. The game checks
                           it for a triggered-only event too
      immediate          — raw paradox-script content for `immediate = { ... }`
      options            — list of `{name?: str, label?: str, ai_chance?: number,
                           effects?: str}`. `name` is the loc key, `ID.a`, `ID.b` and so on if
                           omitted. Defaults to a single "Continue" option.
      title, description — loc values for `ID.t` / `ID.d`
    """
    if kind not in EVENT_KINDS:
        raise ValueError(f"Unsupported event kind: {kind}. Use one of: {', '.join(EVENT_KINDS)}")
    check_identifiers(namespace=namespace, picture=picture or None)
    check_scripts(trigger=trigger, immediate=immediate)
    for i, opt in enumerate(options or ()):
        unknown = [repr(field) for field in opt if field not in _OPTION_FIELDS]
        if unknown:
            raise ValueError(
                f"options[{i}] does not take {', '.join(unknown)}. "
                f"Its fields: {', '.join(_OPTION_FIELDS)}"
            )
        check_identifiers(**{f"options[{i}].name": opt.get("name") or None})
        check_scripts(**{f"options[{i}].effects": opt.get("effects")})
        ai_chance = opt.get("ai_chance")
        if ai_chance is not None and not _NUMBER.fullmatch(str(ai_chance)):
            raise ValueError(f"options[{i}].ai_chance must be a number, got {ai_chance!r}")
    if number < 1:
        raise ValueError(f"number must be 1 or more, got {number}")

    eid = f"{namespace}.{number}"
    options = options or [{}]

    parts: list[str] = [f"{kind} = {{"]
    parts.append(f"\tid = {eid}")
    parts.append(f"\ttitle = {eid}.t")
    parts.append(f"\tdesc = {eid}.d")
    # The mod's own stand-ins. Its events validator asks for real art as long as they are there.
    sprite = picture or ("placeholder_news" if kind == "news_event" else "placeholder_events")
    if not sprite.startswith("GFX_"):
        sprite = f"GFX_{sprite}"
    parts.append(f"\tpicture = {sprite}")
    parts.append("")
    if is_triggered_only:
        parts.append("\tis_triggered_only = yes")
    if fire_only_once:
        parts.append("\tfire_only_once = yes")
    if is_triggered_only or fire_only_once:
        parts.append("")

    if trigger:
        parts.extend(block("trigger", trigger, 1))
        parts.append("")

    if immediate:
        parts.extend(block("immediate", immediate, 1))
        parts.append("")

    # Only operative events can use a name as the log subject. States have IDs, not tags.
    subject = {"state_event": "GetID", "operative_leader_event": "GetName"}.get(kind, "GetTag")
    option_letters = "abcdefghijklmnopqrstuvwxyz"
    loc_keys: list[dict] = [
        {"key": f"{eid}.t", "value": title or f"Event: {namespace} {number}"},
        {"key": f"{eid}.d", "value": description or "TODO: event description."},
    ]

    for i, opt in enumerate(options):
        if i >= len(option_letters):
            raise ValueError("Too many options — only 26 supported")
        opt_id = opt.get("name") or f"{eid}.{option_letters[i]}"
        parts.append("\toption = {")
        parts.append(f"\t\tname = {opt_id}")
        if opt.get("effects"):
            log = f"[GetDateText]: [This.{subject}]: {opt_id} executed"
            parts.extend(indent(logged(log, opt["effects"]), 2))
        if opt.get("ai_chance") is not None:
            parts.append(f"\t\tai_chance = {{ base = {opt['ai_chance']} }}")
        parts.append("\t}")
        parts.append("")
        loc_keys.append({"key": opt_id, "value": opt.get("label") or "Continue"})

    if parts[-1] == "":
        parts.pop()
    parts.append("}")

    return enforce_budget(
        {
            "txt": "\n".join(parts),
            "namespace_directive": f"add_namespace = {namespace}",
            "loc_yml_keys": loc_keys,
        },
        heavy_keys=("txt", "loc_yml_keys"),
    )
