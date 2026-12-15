"""Per-country file manifest.

`list_country_content(tag)` returns every focus / event / decision / idea / MIO / loc
file owned by a tag. Useful as a starting point when the agent is told "work on USA"
and wants the file shortlist instead of grepping.

Country-owned files follow two conventions in Millennium Dawn (cf. CLAUDE.md and
`.claude/rules/`):

  * Focus, decision, idea, MIO, history, OOB files often start with `TAG_` or `<int>_TAG_`
  * Localisation files are `MD_focus_TAG_l_english.yml` (one file per country)
  * Country history files match either an anchored `TAG - ` filename or the
    explicit `common/country_tags/` country-file name. Event files match tag
    prefixes or that mapped country name, ignoring case, a number prefix
    (`05_china`) and an `_events` suffix (`Israel_events`). These are file associations: events
    within a shared file are not claimed to be exclusive to one country.

Output-size aware. By default returns only counts and a small sample of each
category; pass `include=[...]` to opt in to full lists for specific categories.
USA in the real mod has 700+ focuses + 1000+ loc rows — returning all of them by
default exceeds MCP output caps.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional, Sequence

from ..content_registry import CONTENT_TYPES, MANIFEST_CATEGORIES
from ..indexes import (
    CharacterIndex,
    CountryTagIndex,
    DecisionIndex,
    EventIndex,
    FocusIndex,
    IdeaIndex,
    LocalisationIndex,
    ScriptedEffectIndex,
    ScriptedTriggerIndex,
    TraitIndex,
)
from ..indexes.localisation import has_lang_suffix
from ..util.pathing import roots_for
from ..util.response import enforce_budget

_ALL_CATEGORIES = MANIFEST_CATEGORIES


def list_country_content(
    tag: str,
    mod_root: Path,
    *,
    submod_root: Optional[Path] = None,
    focus_index: Optional[FocusIndex] = None,
    event_index: Optional[EventIndex] = None,
    decision_index: Optional[DecisionIndex] = None,
    idea_index: Optional[IdeaIndex] = None,
    loc_index: Optional[LocalisationIndex] = None,
    country_tag_index: Optional[CountryTagIndex] = None,
    character_index: Optional[CharacterIndex] = None,
    trait_index: Optional[TraitIndex] = None,
    scripted_effect_index: Optional[ScriptedEffectIndex] = None,
    scripted_trigger_index: Optional[ScriptedTriggerIndex] = None,
    registry_indexes: Optional[dict[str, object]] = None,
    include: Optional[Sequence[str]] = None,
    limit_per_category: int = 100,
) -> dict:
    """Manifest of files / IDs owned by a tag.

    Args:
      include            — which categories to return in full. Anything not listed
                           returns only its count (+ a tiny sample). Pass `["*"]` for
                           all categories. Default = counts-only for everything.
      limit_per_category — when a category is included, cap its list at this many entries.
    """
    unknown = [c for c in include or () if c not in _ALL_CATEGORIES and c not in ("*", "all")]
    if unknown:
        return enforce_budget(
            {
                "ok": False,
                "error": f"Unknown include categories: {unknown!r:.500}. "
                f"Use '*' or any of: {list(_ALL_CATEGORIES)}",
            }
        )
    tag_upper = tag.upper()
    prefix = tag_upper + "_"
    wanted_full = _resolve_include(include)

    focuses: list[str] = _ids_for_tag(focus_index, tag_upper)
    decisions: list[str] = _ids_for_tag(decision_index, tag_upper)
    ideas: list[str] = _ids_for_tag(idea_index, tag_upper)
    country_file = _country_file(country_tag_index, tag_upper)
    country_stem = Path(country_file).stem if country_file else None
    events, event_files = _events(event_index, tag_upper, prefix, country_stem)
    loc_files: list[str] = _loc_files(loc_index, tag_upper)
    mio_files = _scan_files(
        mod_root,
        "common/military_industrial_organization/organizations",
        prefix=tag_upper,
        submod_root=submod_root,
    )
    history_files = _scan_files(
        mod_root,
        "history/countries",
        prefix=tag_upper,
        submod_root=submod_root,
        country_stem=country_stem,
    )
    oob_files = _scan_files(mod_root, "history/units", prefix=tag_upper, submod_root=submod_root)
    namelist_files = _scan_files(
        mod_root, "common/names", prefix=tag_upper, submod_root=submod_root
    )
    country_tags = _tag_records(country_tag_index, tag_upper)
    characters, character_files = _indexed_country_records(character_index, tag_upper)
    traits, trait_files = _indexed_country_records(trait_index, tag_upper)
    scripted_effects, scripted_effect_files = _indexed_country_records(
        scripted_effect_index, tag_upper
    )
    scripted_triggers, scripted_trigger_files = _indexed_country_records(
        scripted_trigger_index, tag_upper
    )

    raw: dict[str, list[str]] = {
        "focuses": sorted(focuses),
        "events": sorted(events),
        "event_files": sorted(event_files),
        "decisions": sorted(decisions),
        "ideas": sorted(ideas),
        "loc_files": sorted(loc_files),
        "mio_files": mio_files,
        "history_files": history_files,
        "oob_files": oob_files,
        "namelist_files": namelist_files,
        "country_tags": country_tags,
        "characters": characters,
        "character_files": character_files,
        "traits": traits,
        "trait_files": trait_files,
        "scripted_effects": scripted_effects,
        "scripted_effect_files": scripted_effect_files,
        "scripted_triggers": scripted_triggers,
        "scripted_trigger_files": scripted_trigger_files,
    }

    registry_indexes = registry_indexes or {}
    for content in CONTENT_TYPES:
        if content.manifest_extractor is None or not content.index_attribute:
            continue
        index = registry_indexes.get(content.index_attribute)
        extracted = _MANIFEST_EXTRACTORS[content.manifest_extractor](index, tag_upper)
        if len(content.manifest_categories) == 2:
            first, second = extracted
            raw[content.manifest_categories[0]] = list(first)
            file_category = content.manifest_categories[1]
            # Keep scanned MIO files even if the index could not parse them.
            raw[file_category] = sorted(set(second).union(raw.get(file_category, [])))

    counts = {cat: len(items) for cat, items in raw.items()}
    result: dict = {"ok": True, "tag": tag_upper, "counts": counts}

    for cat, items in raw.items():
        if cat in wanted_full:
            truncated = len(items) > limit_per_category
            result[cat] = items[:limit_per_category]
            if truncated:
                result[f"{cat}_truncated"] = True
        else:
            # Small sample so the agent knows what shape the IDs take.
            sample = items[:5]
            if sample:
                result[f"{cat}_sample"] = sample

    if not wanted_full:
        result["hint"] = (
            "Returning counts + samples only. Pass include=['focuses','events',...] "
            "or include=['*'] for full lists, with limit_per_category to cap each."
        )

    return enforce_budget(result, heavy_keys=tuple(_ALL_CATEGORIES))


def _resolve_include(include: Optional[Sequence[str]]) -> set[str]:
    if not include:
        return set()
    if "*" in include or "all" in include:
        return set(_ALL_CATEGORIES)
    return set(include)


def _ids_for_tag(index, tag_upper: str) -> list[str]:
    return index.ids_for_tag(tag_upper) if index is not None else []


def _fold_name(name: str) -> str:
    """Compare file names with case, spaces and underscores folded."""
    return re.sub(r"[\s_]+", "_", name).casefold()


def _event_file_country(stem: str) -> str:
    """Country name an event file is named for: `05_china`, `Israel_events` -> folded name."""
    stem = re.sub(r"^\d+_", "", stem)
    stem = re.sub(r"_events$", "", stem, flags=re.IGNORECASE)
    return _fold_name(stem)


def _events(
    event_index: Optional[EventIndex],
    tag_upper: str,
    prefix: str,
    country_stem: Optional[str] = None,
) -> tuple[list[str], list[str]]:
    if event_index is None:
        return [], []
    event_index.ensure_fresh()
    country_name = _fold_name(country_stem) if country_stem else None
    events: list[str] = []
    files: list[str] = []
    seen_files: set[str] = set()
    for eid in event_index.list_keys():
        rec = event_index.resolve(eid)
        if rec is None:
            continue
        file = rec["file"]
        stem = Path(file).stem
        country_event_file = country_name is not None and _event_file_country(stem) == country_name
        if stem.upper() == tag_upper or stem.upper().startswith(prefix) or country_event_file:
            events.append(eid)
            if file not in seen_files:
                files.append(file)
                seen_files.add(file)
    return events, files


def _tag_file_pattern(tag_upper: str) -> re.Pattern[str]:
    """Match `TAG` as a path or name segment; `\\` is a separator too (Windows relpaths)."""
    return re.compile(rf"(^|[\\/_]){re.escape(tag_upper)}(_|[\\/]|$)")


def _loc_files(loc_index: Optional[LocalisationIndex], tag_upper: str) -> list[str]:
    """Every `*_l_<lang>.yml` named for the tag, in every language, over the index's roots.

    Walks the filesystem rather than the index's records: the index holds only
    the configured `loc_langs`, and a country manifest must list every
    translation. The roots (submod, mod, vanilla) come from the index so the
    listing matches what the index would see.
    """
    if loc_index is None:
        return []
    pattern = _tag_file_pattern(tag_upper)
    out: set[str] = set()
    for root in loc_index._roots():
        d = root / "localisation"
        if not d.is_dir():
            continue
        for p in d.rglob("*.yml"):
            if not p.is_file() or not has_lang_suffix(p):
                continue
            rel = str(p.relative_to(root))
            if rel not in out and pattern.search(rel):
                out.add(rel)
    return sorted(out)


def _tag_records(index: Optional[CountryTagIndex], tag_upper: str) -> list[str]:
    if index is None:
        return []
    rec = index.resolve(tag_upper)
    return [rec["id"]] if rec is not None else []


def _indexed_country_records(index, tag_upper: str) -> tuple[list[str], list[str]]:
    if index is None:
        return [], []
    ids: list[str] = []
    files: set[str] = set()
    for key in index.ids_for_country_tag(tag_upper):
        rec = index.resolve(key)
        if rec is None:
            continue
        ids.append(str(key))
        files.add(str(rec["file"]))
    return sorted(set(ids)), sorted(files)


def _tagged_definitions(index, tag_upper: str) -> tuple[list[str], list[str]]:
    """Include unprefixed IDs in MD_TAG and numbered TAG files, but not shadowed IDs."""
    if index is None:
        return [], []
    ids = []
    files = set()
    tagged = re.compile(rf"(?:(?:MD|\d+)_)?{re.escape(tag_upper)}(?:[_ ]|$)", re.IGNORECASE)
    for key in index.list_keys():
        record = index.resolve(key)
        if record and (
            key.upper().startswith(tag_upper + "_")
            or record.get("tag") == tag_upper
            or tagged.match(Path(record["file"]).stem)
        ):
            ids.append(key)
            files.add(record["file"])
    return ids, sorted(files)


_MANIFEST_EXTRACTORS = {
    "indexed_country_records": _indexed_country_records,
    "tagged_definitions": _tagged_definitions,
}


def _scan_files(
    mod_root: Path,
    subdir: str,
    *,
    prefix: str,
    submod_root: Optional[Path] = None,
    country_stem: Optional[str] = None,
) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    roots = roots_for(mod_root, None, submod_root)
    for root in roots:
        d = root / subdir
        if not d.is_dir():
            continue
        for p in d.rglob("*.txt"):
            if not p.is_file():
                continue
            rel = str(p.relative_to(root))
            if rel in seen:
                continue
            stem = p.stem.upper()
            matched = stem.startswith(prefix + "_") or stem == prefix
            if not matched and "_" in stem:
                matched = stem.split("_")[1] == prefix
            if not matched and country_stem:
                # CountryTagIndex's country_file mapping is the ownership source
                # for long-name history files; don't infer ownership from prose.
                mapped = {country_stem.upper(), f"{prefix} - {country_stem}".upper()}
                matched = stem in mapped
            if not matched and subdir == "history/countries":
                matched = stem.startswith(f"{prefix} - ") and len(stem) > len(prefix) + 3
            if matched:
                seen.add(rel)
                out.append(rel)
    return sorted(out)


def _country_file(index: Optional[CountryTagIndex], tag_upper: str) -> Optional[str]:
    """Return the explicit history-file mapping for a tag, if indexed."""
    if index is None:
        return None
    record = index.resolve(tag_upper)
    if record is None:
        return None
    value = record.get("country_file")
    return str(value) if value else None
