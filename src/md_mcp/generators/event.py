"""Event scaffolder.

Generates a `country_event` / `news_event` / `state_event` block with the canonical
property order, plus matching loc keys (`ID.t`, `ID.d`, and `ID.<a|b|c|...>` per
option). The namespace declaration is also returned so the agent can prepend it
to the events file if missing.
"""

from __future__ import annotations

from typing import Optional

from ..paradox.schema import EVENT_KINDS
from ..util.response import enforce_budget
from ._blocks import block, check_identifiers, check_scripts, indent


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
      is_triggered_only  — when true, omit `mean_time_to_happen`/`trigger`
      fire_only_once     — adds `fire_only_once = yes`
      picture            — sprite id. A full `GFX_...` id is kept as is; a bare suffix
                           gets `GFX_` prepended. Placeholder used if omitted
      trigger            — raw paradox-script content for `trigger = { ... }`
      immediate          — raw paradox-script content for `immediate = { ... }`
      options            — list of `{name?: str, label?: str, ai_chance?: int,
                           effects?: str}`. Defaults to a single "Continue" option.
      title, description — loc values for `ID.t` / `ID.d`
    """
    if kind not in EVENT_KINDS:
        raise ValueError(f"Unsupported event kind: {kind}. Use one of: {', '.join(EVENT_KINDS)}")
    check_identifiers(namespace=namespace, picture=picture or None)
    check_scripts(trigger=trigger, immediate=immediate)
    for i, opt in enumerate(options or ()):
        check_scripts(**{f"options[{i}].effects": opt.get("effects")})
    if number < 1:
        raise ValueError(f"number must be 1 or more, got {number}")

    eid = f"{namespace}.{number}"
    options = options or [{}]

    parts: list[str] = [f"{kind} = {{"]
    parts.append(f"\tid = {eid}")
    parts.append(f"\ttitle = {eid}.t")
    parts.append(f"\tdesc = {eid}.d")
    sprite = picture or "event_generic"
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

    if trigger and not is_triggered_only:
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
        opt_id = f"{eid}.{option_letters[i]}"
        parts.append("\toption = {")
        parts.append(f"\t\tname = {opt_id}")
        parts.append(f'\t\tlog = "[GetDateText]: [This.{subject}]: {opt_id} executed"')
        if opt.get("ai_chance") is not None:
            try:
                ai_chance = int(opt["ai_chance"])
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"options[{i}].ai_chance must be an integer") from exc
            parts.append(f"\t\tai_chance = {{ base = {ai_chance} }}")
        effects = opt.get("effects")
        if effects:
            parts.extend(indent(effects, 2))
        parts.append("\t}")
        parts.append("")
        loc_keys.append({"key": opt_id, "value": opt.get("label") or "Continue"})

    if parts[-1] == "":
        parts.pop()
    parts.append("}")

    txt = "\n".join(parts)
    return enforce_budget(
        {
            "txt": txt,
            "namespace_directive": f"add_namespace = {namespace}",
            "loc_yml_keys": loc_keys,
        },
        heavy_keys=("txt", "loc_yml_keys"),
    )
