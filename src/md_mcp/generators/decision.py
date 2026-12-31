"""Decision scaffolder.

Produces a `<decision_id> = { ... }` block that goes inside an existing decision
category (e.g. `<category> = { ... <decision_id> = { ... } ... }`). Returns the
block as a string plus loc keys.

The output is structured to satisfy `check_common_mistakes.py`:
  * Dynamic conditions go in `available`, not `allowed` (allowed locks at game start)
  * `original_tag` instead of `tag` when restricting to a country (civil-war safe)
"""

from __future__ import annotations

from typing import Optional

from ..util.response import enforce_budget
from ._blocks import (
    block,
    check_identifiers,
    check_scripts,
    check_value,
    indent,
    logged,
    placeholder_title,
)


def generate_decision(
    *,
    id: str,
    tag: Optional[str] = None,
    icon: Optional[str] = None,
    cost: int = 25,
    days_remove: Optional[int] = None,
    days_re_enable: Optional[int] = None,
    allowed: Optional[str] = None,
    visible: Optional[str] = None,
    available: Optional[str] = None,
    complete_effect: Optional[str] = None,
    remove_effect: Optional[str] = None,
    cancel_trigger: Optional[str] = None,
    state_target: bool = False,
    target_root_trigger: Optional[str] = None,
    target_trigger: Optional[str] = None,
    ai_base: int = 1,
    title: Optional[str] = None,
    description: Optional[str] = None,
) -> dict:
    """Scaffold a single decision block.

    Args:
      id                  — decision id
      tag                 — country tag for the auto-allowed `original_tag = X` guard. Leave it
                            out when the category has that guard: the mod rejects a second one
      icon                — decision icon, emitted verbatim; generic_decision if omitted
      cost                — political-power cost (or other resource, depending on script)
      days_remove         — `days_remove = N` (decision stays active for N days)
      days_re_enable      — cooldown after completion
      allowed             — raw script for the once-at-load `allowed = { ... }` block
                            (typically only `original_tag = X` and dlc gates)
      visible             — raw script for `visible = { ... }`
      available           — raw script for `available = { ... }` (dynamic conditions)
      complete_effect     — raw script for `complete_effect = { ... }`, log auto-prepended.
                            No block if omitted
      remove_effect       — raw script for `remove_effect = { ... }` (when `days_remove`), log
                            auto-prepended
      cancel_trigger      — raw script for `cancel_trigger = { ... }`
      state_target        — set `state_target = yes` (state-scope decision)
      target_root_trigger — `target_root_trigger = { ... }` (cheap initial filter)
      target_trigger      — `target_trigger = { FROM = { ... } }` (per-target filter)
      ai_base             — `ai_will_do.base` weight (1 = default)
      title, description  — loc values for `ID` / `ID_desc`
    """
    check_identifiers(id=id, tag=tag or None)
    check_value("icon", icon)
    check_scripts(
        allowed=allowed,
        visible=visible,
        available=available,
        complete_effect=complete_effect,
        remove_effect=remove_effect,
        cancel_trigger=cancel_trigger,
        target_root_trigger=target_root_trigger,
        target_trigger=target_trigger,
    )
    parts: list[str] = [f"\t{id} = {{"]
    parts.append(f"\t\ticon = {icon or 'generic_decision'}")
    parts.append("")

    if state_target:
        parts.append("\t\tstate_target = yes")
    if target_root_trigger:
        parts.extend(block("target_root_trigger", target_root_trigger, 2))
    if target_trigger:
        parts.extend(block("target_trigger", target_trigger, 2))
    if state_target or target_root_trigger or target_trigger:
        parts.append("")

    if allowed or tag:
        parts.append("\t\tallowed = {")
        if allowed:
            parts.extend(indent(allowed, 3))
        else:
            parts.append(f"\t\t\toriginal_tag = {tag}")
        parts.append("\t\t}")
        parts.append("")

    if visible:
        parts.extend(block("visible", visible, 2))
        parts.append("")

    if available:
        parts.extend(block("available", available, 2))
        parts.append("")

    parts.append(f"\t\tcost = {cost}")
    if days_remove is not None:
        parts.append(f"\t\tdays_remove = {days_remove}")
    if days_re_enable is not None:
        parts.append(f"\t\tdays_re_enable = {days_re_enable}")
    parts.append("")

    if cancel_trigger:
        parts.extend(block("cancel_trigger", cancel_trigger, 2))
        parts.append("")

    log = f"[GetDateText]: [Root.GetTag]: Decision {id}"
    if complete_effect:
        parts.extend(block("complete_effect", logged(f"{log} completed", complete_effect), 2))
        parts.append("")

    if remove_effect:
        parts.extend(block("remove_effect", logged(f"{log} removed", remove_effect), 2))
        parts.append("")

    parts.extend(block("ai_will_do", f"base = {ai_base}", 2))
    parts.append("\t}")

    return enforce_budget(
        {
            "txt": "\n".join(parts),
            "loc_yml_keys": [
                {"key": id, "value": title or placeholder_title(id, tag)},
                {"key": f"{id}_desc", "value": description or "TODO: decision description."},
            ],
        },
        heavy_keys=("txt", "loc_yml_keys"),
    )
