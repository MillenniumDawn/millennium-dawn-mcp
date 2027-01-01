# Tool & Resource Reference

Registered tools and resource templates, grouped by purpose. Output shapes show the
**default** behaviour — most tools have detail-tier or `limit` knobs.

All tools return either `{"ok": True, ...}` or `{"ok": False, "error": "..."}`.
Single-record resolvers add the target id/key to the error response so the
agent can correlate without remembering its own arguments.

An argument a tool does not take is refused before the tool runs, with an error
that names the tool's parameters. A misspelt name such as `paths=` for `files=`
used to be dropped silently, so the call ran with its defaults.

Every list-returning tool is **output-budget aware**: see
[`output-budgets.md`](./output-budgets.md). The defaults below are designed
to fit in <5 KB; you opt into bigger responses explicitly.

A page that is too big for one response is cut to the rows that fit, whatever `limit`
asked for. `truncated` and `size_truncated` are then true, `returned` counts the rows you
got and `<list>_dropped` the rows left out. The next page starts at `offset + returned`.
When several lists share one `limit` and `offset`, all of them are cut to the same length.

---

## Resolvers — "where is X defined?"

When `resolve_focus`, `resolve_sprite`, `resolve_event`, `resolve_decision`,
`resolve_idea`, `resolve_scripted_effect`, or `resolve_scripted_trigger` misses and
its index could not read or parse some files, the not-found response adds
`index_errors: {total, sample, truncated}`. `sample` holds at most 5
`{file, error}` entries. The id may be defined in one of those files, so the miss is
not proof. The key is absent when the index read every file.

When an id is defined more than once, `resolve_ai_strategy` and the name-indexed
resolvers (country tag, character, trait, scripted effect and trigger, technology,
dynamic modifier, modifier definition, history, division template, OOB) report the
winning definition and add `also_defined_in: [{file, line}]` (at most 20) with
`also_defined_in_total` and `also_defined_in_truncated` for the ones it shadows.
`resolve_on_action` lists additive definitions in `sources` instead (up to 100).

### `resolve_focus(focus_id: str) -> dict`

Look up a focus by ID and return file/line plus parsed metadata.

```json
{
  "ok": true,
  "id": "ISR_idf_modernization",
  "file": "common/national_focus/MD_ISR_focus.txt",
  "line": 1234,
  "kind": "focus_tree",
  "parsed": {
    "x": 8, "y": 3, "cost": 10,
    "icon": "GFX_focus_generic_military",
    "prerequisites": [["ISR_armed_forces"]],
    "mutually_exclusive": ["ISR_pacifist_route"],
    "relative_position_id": "ISR_armed_forces"
  }
}
```

`prerequisites` is a list of OR-groups; each inner list is a set of prereqs
where any one satisfies that requirement.

A focus whose icon depends on triggers has `"icon": null` and `icons`, the names of
all icons it can show, in the order the game tries them.

When an id is defined more than once, `parsed` comes from the definition the
index picked (the last one), matched by its line. If no definition starts on
the indexed line, or several do, the call returns `ok: false` with an `error`
instead of guessing. A stale index is the usual cause; rebuild it.

### `resolve_loc(key?: str, lang?: str, keys?: list[str], offset?: int) -> dict`

Look up a localisation key. Falls back to English if missing in the requested
language. Returns `{value, file, line, lang}`. Only the configured `loc_langs`
(default: `default_lang` plus `en`) are indexed; any other language is answered by a
slower on-demand scan of that language's files. The codes are `en`, `pt-br`, `de`,
`fr`, `es`, `pl`, `ru`, `ja`, `zh-cn` and `ko`; an unknown one is an error.

Pass `keys` to look up many keys in one call (a `key` given too goes first;
duplicates are dropped). The batch answer is `{ok, lang, total, offset, found,
missing, results, truncated, next_offset}`: `results` holds the
`{key, lang, value, file, line}` records in request order, `missing` the keys
with no value. When the answer would pass the output budget it stops early;
call again with `offset=next_offset` for the rest.

### `resolve_sprite(name: str) -> dict`

Look up a sprite by name (e.g. `GFX_focus_generic_military`). Returns
`{name, kind, texturefile, file, line}`. `kind` is `spriteType`,
`corneredTileSpriteType`, etc., in that spelling even where the file writes
`SpriteType` or `spritetype`. With no `HOI4_PATH` configured, a vanilla-only
sprite missing from the mod's `.gfx` index falls back to the committed
`tools/validation/vanilla_sprites.txt` manifest, returning `{name, source:
"vanilla_manifest"}` (names only — no file/line/texturefile).

### `resolve_event(event_id: str) -> dict`

`event_id` is `namespace.number` (`isr.42`, not `42`). Returns `{kind,
namespace, file, line, file_namespaces}`. `file_namespaces` lists *every*
namespace declared in the file — useful when an event uses a namespace that
isn't declared at the top.

### `resolve_decision(decision_id: str) -> dict`

Returns `{id, category, file, line, parsed}`. `parsed` includes `cost`,
`days_remove`, `fire_only_once`, whether `ai_will_do` is present, and summaries
of `visible`, `available` and `target_root_trigger`. Missing fields are `null`
except for the `ai_will_do` presence flag. Script excerpts here and in the
resolvers below are capped at 240 characters, ending in `...` when clipped.
Read `md://decision/{id}` for the complete decision.

### `resolve_decision_category(category_id: str) -> dict`

Looks up the top-level category in `common/decisions/categories/`. Returns
its file and line plus `parsed.allowed`, `parsed.visible` and `parsed.icon`.

### `find_mios(query?, limit=50, offset=0) -> dict`

Search organization and template IDs by substring. Each match gives the ID,
kind, file and line. `total`, `returned` and `truncated` describe the page.

### `resolve_mio(mio_id, limit=50, offset=0) -> dict`

Returns the definition's file and line, `include_chain` (nearest parent first,
up to 50 IDs), and the effective `allowed`, `visible` and `available` entries
in `gates`. Each entry names its source organization and summarizes the script.
A child replaces a gate or clears it with `delete_included_values`. A cycle or
missing template returns `ok: false` and the failing `target`, not partial gates.

`initial_trait_source` names the last organization to set the initial trait.
`traits` pages the remaining tokens with their source and last `overridden_by`,
if any, after additions and removals. `traits_total`, `traits_returned` and
`traits_truncated` describe the page. This does not score bonuses.

### `resolve_ai_strategy(strategy_id: str) -> dict`

Returns a named strategy's file, line and `enable` summary. A direct tag in
`allowed`, a tag filename or a tag prefix can identify the country. When its
`TAG_ai_behavior` rule exists, `ai_behavior` gives the rule ID, file, line and
arguments for `ai_path_report`. Otherwise `ai_behavior` is `null`.

### `resolve_scripted_gui(gui_id, limit=50, offset=0) -> dict`

Returns the GUI's file, line, `context_type` and `window_name`. `effects` and
`triggers` list the GUI's bindings. `scripted_effects` and `scripted_triggers`
list direct calls that match indexed definitions, including nested calls.
`limit` and `offset` apply to each list, with separate `_total`, `_returned`
and `_truncated` fields.

### `resolve_idea(idea_id: str) -> dict`

Returns `{id, category, slot, file, line}`. `slot` is the ideas group
(country, political_advisor, mobilization_laws, etc.).

### `resolve_country_tag(tag: str) -> dict`

Look up a country tag in `common/country_tags/`. Returns `{tag, country_file,
file, line}`.

### `resolve_character(character_id: str) -> dict`

Look up a character in `common/characters/`. Returns `{id, file, line}`.

### `resolve_trait(trait_id: str) -> dict`

Look up a country or unit leader trait. Returns `{id, file, line}`.

### `resolve_scripted_effect(effect_id: str) -> dict`

Look up a scripted effect definition. Returns `{id, file, line}`.

### `resolve_scripted_trigger(trigger_id: str) -> dict`

Look up a scripted trigger definition. Returns `{id, file, line}`.

### Other content definitions

Each of these kinds has a resolver that takes one id and a finder that takes
`query`, `limit` and `offset`:

| Content | Resolve | Find |
|---|---|---|
| On-actions | `resolve_on_action(on_action_id)` | `find_on_actions` |
| Technologies | `resolve_technology(technology_id)` | `find_technologies` |
| Dynamic modifiers | `resolve_dynamic_modifier(modifier_id)` | `find_dynamic_modifiers` |
| Modifier definitions | `resolve_modifier_definition(modifier_id)` | `find_modifier_definitions` |
| Country history | `resolve_country_history(tag)` | `find_country_histories` |
| Division templates | `resolve_division_template(template_id)` | `find_division_templates` |
| OOB files | `resolve_oob(oob_id)` | `find_oobs` |

Template IDs use `<OOB filename>:<template name>` so same-named templates from
different files remain distinct. An OOB id is its filename without `.txt`.
`resolve_on_action` also returns bounded `sources` because on-action blocks add
together across files instead of replacing one another.

`check_refs(kinds=[...])` can audit technology checks/grants, dynamic modifiers,
OOB names, and division-template names. Include on-action and history files in
`files=` to audit the event, technology, tag, and other supported references
inside them. Template checks confirm that a matching template exists, in
`history/units` or made by an effect, without guessing which OOB owns a reused
name. On-action hooks have no incoming script
call syntax to audit; modifier-key validation remains the responsibility of
`validate`'s `validate_modifiers` validator. Explicit `files=` scopes are capped
at 200 files; results use the standard output budget and pagination.

### `show_definition(kind: str, id: str, offset?: int) -> dict`

Return the source text of one indexed definition, so an agent can read it
without a `resolve_*` call and a file read. `kind` is one of `focus`, `event`,
`decision_category`, `decision`, `idea`, `country_tag`, `character`, `trait`,
`scripted_effect`, `scripted_trigger`, `on_action`, `technology`,
`dynamic_modifier`, `modifier_definition`, `country_history`, `oob`,
`division_template`, `mio`, `ai_strategy`, `scripted_gui` or `sprite`
(localisation values come from `resolve_loc`).

Returns `{ok, kind, id, file, line, end_line, txt, txt_bytes,
txt_returned_bytes, txt_truncated, txt_total_chars, txt_offset,
txt_next_offset}`. The text is sliced from the file as written, comments
included, starting at the definition the index picked (the same one
`resolve_*` reports for a duplicate id). `country_history` and `oob` return
the whole file. Long text pages by character: call again with
`offset=txt_next_offset` until it is null. If the id no longer starts on its
indexed line, for example right after an edit, the call returns `ok: false` and
says the index may be stale. A miss lists files the index could not read in
`index_errors`.

### `list_country_content(tag: str, include?: list[str], limit_per_category?: int) -> dict`

Per-country manifest. **Default returns counts + 5-item samples only.** Pass
`include=["focuses", "events"]` for full lists of those categories, or
`include=["*"]` for everything. Each included category is capped at
`limit_per_category` (default 100), and `<category>_truncated` says whether it has more.
If the lists together are too big for one response, all are cut to the same length:
include fewer categories, or page one with its `find_*` tool, such as
`find_scripted_triggers(query="UKR_")`. An unknown category name returns `ok: false`
listing the valid ones.

Categories: `focuses`, `events`, `event_files`, `decisions`, `ideas`,
`loc_files`, `mios`, `mio_files`, `ai_strategies`, `ai_strategy_files`,
`scripted_guis`, `scripted_gui_files`, `history_files`, `oob_files`, `namelist_files`,
`country_tags`, `characters`, `character_files`, `traits`, `trait_files`,
`scripted_effects`, `scripted_effect_files`, `scripted_triggers`, and
`scripted_trigger_files`.

Country history files include anchored `TAG - ...` names (including numbered
variants) even when the name differs from the `common/country_tags/` country
name, plus exact mapped country filenames. The tag ends at the ` - ` boundary,
so a similar prefix such as `TAGX - ...` does not match. Event files match the
tag prefix or the mapped country name. Name matching ignores case, treats
spaces and underscores alike, and allows a number prefix and an `_events`
suffix (`05_united_kingdom.txt`, `Israel_events.txt`). Listed event IDs are in those associated
files; they may describe shared content and do not imply exclusive ownership.
The manifest does not infer ownership from mentions inside event bodies.
Submod files take precedence over mod files at the same relative path.

```json
{
  "ok": true,
  "tag": "USA",
  "counts": { "focuses": 712, "events": 401, "decisions": 56, ... },
  "focuses_sample": ["USA_alpha", "USA_beta", ...],
  "hint": "Returning counts + samples only. Pass include=['focuses',...]..."
}
```

---

## Parsers — direct AST

### `parse_file(path: str, max_bytes?: int, top_level_only?: bool) -> dict`

Parse a `.txt`/`.gfx` paradox script file. `path` is absolute or relative to mod
root; relative paths always resolve against mod root, never vanilla. Absolute
paths must resolve (after following symlinks and `..`) inside `mod_root` or
`vanilla_path`, when configured — anything else, plus non-regular files and
unsupported extensions, is rejected with `ok=False`.

- **`max_bytes=500_000`** (default) — files larger than this are refused with
  a pointer to the right `resolve_*` tool. Set to `0` to disable. It does not
  apply to `top_level_only`.
- **`top_level_only=True`** — returns only `{name, line}` per top-level node,
  with `top_level_total` and `top_level_truncated`. A compact orienting view for
  big files (e.g. an entire `focus_tree`); a list over the response budget keeps
  the nodes that fit.

Default returns `{"ok": true, "path": ..., "size": ..., "root": <AST>}`.

### `parse_string(text: str) -> dict`

Parse a snippet of paradox script. Useful for validating a generator's output
before writing it.

Returns `{"ok": true, "root": <AST>}` or `{"ok": false, "error": ...}`.

The `<AST>` shape is a tagged-union JSON: every node is `{name, operator, value, line}`
where `value` is `null | str | num | {symbol: str} | [Node, ...]` (block) — see
[`parser.md`](./parser.md) for the full grammar.

---

## Script documentation

### `lookup_docs(kind, key?, limit?, offset?, content_offset?, content_limit?) -> dict`

Look up an exact effect, trigger, or modifier key in the matching
`resources/documentation/*_documentation.md` file. Omit `key` to page the
available keys. `kind` is `effect`, `trigger`, or `modifier`, or `doc` or
`rule` for the Markdown files in `.claude/docs` and `.claude/rules` (aliases
`docs`, `claude_docs`, `rules`, `claude_rules`); key matching is
case-sensitive. `skill`/`skills` lists `.claude/skills/<name>/SKILL.md` and
`references/*.md`; a skill resolves by the skill directory name, its
`SKILL.md` path, or its frontmatter `name`, and reference files by
`<name>/<file>`, with parsed scalar frontmatter shown on exact results.
Missing keys return up to five close-match `suggestions`,
paginated by `limit` and `offset`.

Exact results return every definition for the key in `entries`, preserving
repeated upstream definitions. Each definition includes the Markdown `content`,
`file`, `line`, and `end_line`. List results include key and source location
without content. Both modes return `total`, `returned`, and `truncated`, and
keep the entries that fit the 100 KB output budget. Continue at `offset + returned`.
If the first definition is too large, use a content window.

### Within-entry content windows

A single documentation entry can exceed the whole response budget on its own
(a 110 KB wall of `x` characters is a real failure mode). Dropping the entry
would make its content unretrievable, so exact results accept two optional
parameters, `content_offset` and `content_limit`, that return a bounded
character window of `content` instead:

- Offsets are **Unicode code points** (Python `str` indices) into the entry's
  full `content`, never bytes or lines. This handles huge lines, multi-byte
  characters, and JSON escaping expansion.
- Each windowed definition carries `content_offset` (start actually
  delivered), `content_total` (full length in characters),
  `content_complete`, and `content_next_offset` (the offset to pass in the
  next call, or `null` when done). Sequential calls starting at
  `content_offset=0` and stepping to `content_next_offset` reconstruct the
  content with no gaps.
- The window applies per definition; for keys with repeated definitions,
  each delivered entry gets its own window and continuation metadata.
- The final chunk per entry is clipped below the requested characters when
  the **serialized JSON** would exceed the budget. Control characters
  (6-byte `\uXXXX` escapes), tabs, and newlines expand past their raw text
  size, so `len(content)` may be smaller than `content_limit`. Continue with
  `content_offset=content_next_offset`; nothing is lost.
- If entry metadata exceeds the remaining response budget, windowed entries
  omit `aliases`, `title`, `frontmatter`, and `description`, listing the omitted
  fields in `metadata_dropped`. The key, file, line range, and content
  continuation stay available. Metadata that fits stays unchanged.
- `content_offset` and `content_limit` clamp negatives to `0` like the other
  pagination bounds; a `content_limit=0` call returns entry provenance with
  an empty window.

Omitting both parameters keeps the original whole-entry behaviour: small
documents are returned unchanged, and entries too large for one response are
dropped by the size guard (`entries_dropped`). Call again with
`content_offset`/`content_limit` to retrieve their content in windows.

Returns `{ok, kind, key?, total, returned, truncated, entries}` on a hit or
list, and `{ok: false, kind, key?, total, returned, truncated, error, suggestions}`
on a miss. A missing upstream documentation file is reported as an error
instead of scanning other sources.

---

## Validation

### `check_equipment_variant(text: str, limit?: int, offset?: int) -> dict`

Check one `create_equipment_variant = { ... }` block against the current mod's
hull-slot and module-category rules. The text may include enclosing effect
scopes but must contain exactly one variant with a scalar `type` and a `modules`
block. `limit` (default 100) and `offset` paginate compatibility issues.

This checks whether the chosen modules fit the hull. It does not check whether
a variant is consumed before its equipment technology is assured. Use the mod's
`equipment_variants` validator through `validate(validator="equipment_variants")`
or `lint(validators=["auto"])` for those availability warnings in mod files.
That validator does not check individual module technology unlocks.

The upstream compatibility helper intentionally skips equipment types without
indexed module slots, so a clean result only means no slot/module issue was
found for a checkable type.

Returns `{ok, valid, issues_total, returned, truncated, issues}`. Each issue is
`{line, severity: "error", kind, message, hull}`.

### `validate(validator?, staged_only?, files?, strict?, severity_min?, limit?, counts_only?, delta?, baseline?) -> dict`

Run one validator or the full fast suite. Set `delta=True` to return only new
issues compared with a baseline snapshot. Each validator gets the arguments the
mod's CI gives it, such as `--check-buildability` for `ai_equipment`.

- **`validator`** — name from `validate_list` (`localisation`, `focus_id`,
  etc.). Omit to run implicit run-all validators. This skips slow
  `unused_scripted` and `unused_textures`, plus `standardization` and
  `mesh_textures`; all remain available by explicit name. If the checkout has
  no validators or only opt-in validators, the default run returns `ok: false`.
- **`staged_only=True`** — restrict to git-staged files. With `files`, only
  requested paths with staged changes are in scope.
  The MCP passes Git's NUL-parsed staged paths to upstream validators through
  `MD_STAGED_FILES`; paths containing newline characters are rejected because
  upstream's environment format is newline-delimited.
- **`files=[...]`** — scope validator inputs to these paths when the validator
  supports input scoping, then post-filter issues to the same paths. An issue
  about several files, such as a duplicate ID, stays when any of them is in
  scope: `file` is where the validator reports it, and the message gives the
  other places. `file` has no folder when the validator gives none and several
  of the paths have that name. Each path is looked up in `submod_root`, then
  `mod_root`. If any is in neither, nothing runs and the call returns `{ok:
  false, error: "scope file not found: …", missing: [...]}`. The `error` names
  the first missing path. If the list is over the response budget,
  `size_truncated` is true and `missing_dropped` counts the paths left out.
- **`strict=True`** — treat warnings as errors in the summary counts.
- **`severity_min="info"`** — drop issues below this floor. `"info"`,
  `"warning"`, `"error"`.
- **`limit=500`** — cap issues returned. `-1` removes the count limit, not the
  byte budget. `truncated` flags omitted details. When the budget cuts the
  list, `issues` keeps the first complete findings that fit and `issues_dropped`
  counts the additional omissions. Counts and `issues_total_after_filter` stay
  accurate.
- **`counts_only=True`** — return just per-validator counts; skip the issues array.
- **`delta=True`** — dedupe findings and return only issues absent from the baseline.
- **`baseline`** — required when `delta=True`. One of: an issue-list JSON
  file (absolute path, or any path with a separator or `.json` suffix); a
  sidecar directory containing `baseline-meta.json` plus per-validator
  `<slug>.json` files (the upstream `baseline_check.py` layout); or a bare
  ref name resolved under `cache_dir/validator-baselines/<safe-ref>.json`.
  Ref names may contain slashes (e.g. `origin/main`, `issue/21-...`); a
  missing or stale sidecar directory whose `baseline-meta.json` carries a
  `toolshash` that disagrees with the current validator generation errors
  out instead of producing false NEW findings. The hash covers the files that
  the mod's `validator-cache.yml` workflow names, so a baseline from the mod's
  CI works for the same validators.

Returns `{ok, validators, counts: {error, warning, info}, issues, issues_total_after_filter, truncated}`.

Suppression: upstream `known-false-positives.md` says a `GFX_*` sprite absent
from `interface/*.gfx` is fine when `tools/validation/vanilla_sprites.txt` lists
it. The `missing-focus-icon` and `missing-decision-icon` findings are dropped
only when a sprite named in the message is in that manifest (for decisions, any
of the `X / GFX_decision_X / GFX_X` candidates). Nothing else is suppressed, and
without the manifest nothing is. The runner drops these before the tool sees
them; the count is reported as `suppressed` next to `suppression_source` on
each `validators[]` entry and on the run-all summary, so the suppressed count
represents hidden real findings, not invented ones.

In delta mode, baseline and current file paths go through the same attribution
before keys are compared, so a bare `a.txt` in a sidecar matches
`events/a.txt`. File-level findings (no line, file present) match on
`(severity, category, file, message)` so they aren't lost in `unclassified`;
severity stays in the key so an existing warning that escalates to an error
still reads as NEW. Findings with no resolvable file at all (or an ambiguous
bare name) cannot be compared, so they are dropped from `issues` and counted
in an extra `unclassified` field. Each deduped issue is counted once in the
per-validator `counts`, under the validator that reported its final severity,
so the breakdown sums to the top-level `counts`.

Findings on a line match on the mod's own key: severity, category, file and
message, without the line numbers in the message. So an edit that moves a
finding to another line doesn't make it NEW. When a file has more copies of the
same finding than the baseline, the extra copies are NEW.

### `validate_list(limit?, offset?) -> dict`

Enumerate available validators with their titles. Each entry includes
`title_source`: `scraped` means the title came from a static quoted `TITLE`
assignment, while `derived` means it fell back to the validator filename.
`limit` (default 200) and `offset` (default 0) page the list and accept numeric
strings/floats like the other paginated tools. Negative limits yield empty
pages; negative offsets clamp to zero.

Returns `{ok, total, returned, truncated, validators}`.

```json
{
  "ok": true,
  "total": 42,
  "returned": 20,
  "truncated": true,
  "validators": [
    {"name": "localisation", "title": "Localisation Validator", "title_source": "scraped", "module": "validate_localisation"},
    {"name": "focus_id", "title": "Focus Id", "title_source": "derived", "module": "validate_focus_id"},
    ...
  ]
}
```

### `lint(mode?, files?, checks?, validators?, severity_min?, limit?, counts_only?) -> dict`

Run the **full linting suite**. Wraps the `Millennium-Dawn/tools/linting/`
checks and the mod-side `style` validator behind one tool, the one-stop-shop
for "check this code's quality."

- **`mode`** — `"changed"` (default) | `"staged"` | `"all"`.
  - `"changed"` = staged + unstaged + untracked (everything `git status --porcelain` sees). This is what you want mid-edit before anything is committed.
  - `"staged"` = only files in the git index — matches pre-commit's view.
  - `"all"` = brute scan every matching file under the mod root. Slow; use when you want a clean baseline.
  - `"changed"` and `"staged"` ask Git for the scope. If Git cannot run, exits
    nonzero, or times out after 15 seconds, no check runs and the call returns
    `{ok: false, error, scope_error: {mode, command, exit_code, reason, stderr_tail}}`.
    That includes a mod root that is not a Git checkout: the default `lint()`
    fails there, where it used to return a clean empty run. `exit_code` is null
    when Git never ran or timed out, and `stderr_tail` is the last 1,000 bytes
    of Git's stderr. A Git run that succeeds with no files is still a clean
    no-op. `files=[...]` and `mode="all"` never call Git.
- **`files=[...]`** — explicit mod-relative paths or absolute paths inside the mod
  root. Absolute paths are normalized to mod-relative paths; escapes are errors.
  Overrides `mode`. Each check filters this list by its own file-pattern (e.g. `mod_encoding` only looks at `.mod`,
  and `common_mistakes` only at `.txt` under `common/`, `events/`, `history/`, or `music/`).
  Paths that exist in neither the mod nor the submod are listed in `missing`.
  If all requested paths are missing, the call returns `ok: false`.
- **`checks=[...]`** — subset of:
  - `common_mistakes` (`check_common_mistakes.py` — threat scale, scope, modifiers)
  - `mod_encoding` (`validate_mod_encoding.py` — `.mod` UTF-8 validity)
  - `loc_encoding` (`validate_localization_encoding.py` — English loc YAML BOM)
  - `changelog` (`check_changelog.py` — ordering in the top version of `Changelog.txt`)
  - `tick_spot_check` (upstream deterministic tick checks for explicitly scoped changed `.txt` files)

  Omit to run the four default checks. `tick_spot_check` is opt-in because it
  is more expensive and requires an explicit file scope; an empty applicable
  scope skips it. The changelog check runs when `Changelog.txt` is in scope, or
  for `mode="all"`.

  Brace matching, basic style, and coding standards are no longer separate
  checks. They were absorbed into `tools/validation/validate_style.py` on the
  mod side.
- **`validators=[...]`** — choose the mod validators (`tools/validation/`) to
  merge into the same response. When omitted, `style` runs for `mode="all"` or
  when the resolved scope contains a `.txt` file under `common/`, `events/`, or
  `history/`. A clean tree or explicit non-script-only scope runs no validator.
  Pass an explicit `[]` to disable all validators. Other explicit selections
  replace the default and retain exact/union semantics. Validators use the base
  mod only. Explicit overlay-owned or uncheckable scopes and changed/staged
  scopes from a distinct overlay worktree fail the validator checks before
  dispatch; other selected lint checks still run. Full-tree validator results
  report `validator_root: "base"` when an overlay is configured.
  - `["auto"]` — select validators by the files in scope, the way the mod's CI
    does. That is about 40 for a script file and 20 for localisation or
    interface files, and takes a minute or two. Global cross-reference
    validators (`variables`, `set_variables`, `cosmetic_tags`) are among them:
    they check your files and look names up in the whole mod. Relevant `.txt`
    files under `common/`, `events/`, and `history/` also select
    `equipment_variants`, which reports `equipment-variant-unavailable`
    warnings at the consuming variant's file and line when equipment
    technology is not yet assured. The slow two (`unused_scripted`,
    `unused_textures`) are never auto-selected.
  - `["*"]` — every implicit run-all validator (same exclusions as `validate`).
  - Explicit names run exactly those; sentinels and names union. For example,
    `["history"]` runs `history`, not `history` plus the default `style`.

  A deleted file, or the old name of a renamed one, is not passed to a
  validator. The other files in scope are checked as usual.

  Validator issues are attributed back to real mod paths, then post-filtered to
  the file scope, as in `validate`. Each `validator:<name>` entry reports the
  on-scope `total` and `total_mod_wide`, so a nonzero mod-wide count is visible
  even when your files are clean. For `equipment_variants`, a context change
  may affect an unchanged consumer. Context paths include `.txt` files under
  `common/technologies/`, `common/technology_tags/`, `common/bookmarks/`,
  `history/countries/`, `common/decisions/categories/`,
  `common/national_focus/`, and `events/`, plus `.txt` files under `common/`,
  `events/`, or `history/` containing event-call tokens. Deleted context files
  and rename sources also count in changed and staged modes.
  When one of these files changes, warnings at unchanged consumers may be
  included at their original file and line with `scope: "related"`. This marks
  a potentially related warning; the upstream validator provides no dependency
  metadata to prove the edit caused it. The check entry's `related` count is
  the full number of such warnings; `total` remains the count on changed
  files. Overall lint counts include related warnings, and
  `issues_total_after_filter` includes those
  passing `severity_min`. The final `issues` array is subject to `limit` and
  the response byte budget; `truncated` flags omitted details. Issues without
  a resolvable file — some validators bury the filename in the message or omit
  it — are counted as `unattributed` on the entry. The first few appear in
  `issues` as samples (`scope: "unattributed"`) to avoid flooding the response.

  The runner suppresses manifest-backed icon findings before lint sees them.
  Lint reports the count as `suppressed_mod_wide` on each check and the summary.
  It is not restricted to the linted files. `total_mod_wide` counts all findings
  before suppression, including off-scope and unattributed findings.
- **`severity_min="info"`** — drops issues below `info` / `warning` / `error`.
- **`limit=500`** — caps the issues array. `truncated` flags details omitted by
  this limit or the response byte budget.
- **`counts_only=True`** — omit the issues array; return per-check + overall counts only.

Overall severity counts and `issues_total_after_filter` include findings hidden
by a check wrapper's own per-check cap (200 diagnostics) or byte-budget drop.
`truncated` is true when a wrapper omits diagnostics, or when the requested
issue limit or final response budget omits details. Per-check `total` remains
the complete count even when fewer issues are available to return.

Returns:

```json
{
  "ok": true,
  "mode": "staged",
  "checks_run": ["common_mistakes", "mod_encoding", ...],
  "validators_run": ["style"],
  "failed_checks": [],
  "counts": { "error": 3, "warning": 14, "info": 0 },
  "issues_total_after_filter": 17,
  "truncated": false,
  "checks": [
    { "name": "common_mistakes", "ok": true, "total": 12, "exit_code": 1 },
    { "name": "loc_encoding", "ok": true, "total": 3, "exit_code": 1 },
    { "name": "validator:style", "ok": true, "total": 2, "total_mod_wide": 37 },
    ...
  ],
  "issues": [
    { "check": "common_mistakes", "file": "...", "line": 42, "message": "...", "severity": "warning" },
    { "check": "validator:style", "file": "...", "line": 7, "message": "...",
      "severity": "warning", "category": "missing-can-staff-guard" },
    ...
  ]
}
```

`validators_run` always reports the selected validators. With `validators`
omitted, it is `["style"]` for full-tree or applicable script scopes and `[]`
for clean or non-script-only scopes. It is also `[]` when validators are
explicitly disabled or when `["auto"]` has no domain match.

Per-check failures are **isolated**. If a lint script or requested validator is
missing, unavailable, or crashes, the corresponding entry in `checks` has
`ok: false` and an `error` field, but the rest of the run still completes. The
top-level `ok` is false when any per-check status fails, and `failed_checks`
lists those check names. An unavailable default `style` validator is therefore
a setup failure whenever the current scope selects it, never a clean zero-issue
result.

When a check's filtered file list is empty (e.g. `mod_encoding` in
`mode="changed"` with no modified `.mod` files), the dispatcher skips that
check entirely and reports it with `skipped: "no files in scope"`. The same
applies to `mode="all"` when nothing matches at all. `mod_encoding` with no
`.mod` files anywhere under the mod root reports
`skipped: "no .mod files found"` rather than failing as a setup error.

**Tip:** start with `lint(counts_only=True)` to see which checks fired, then
re-call with `checks=["<one>"]` to get the full issue list for just that check.

### `review_branch(base?: str, offset?: int) -> dict`

Run `tools/analysis/review_branch.py` against `base` (default `main`). The
human-readable `report` is clipped at a UTF-8 byte boundary below the response
budget. `report_bytes` is the original size, `report_returned_bytes` is the
emitted size, and `report_truncated` reports whether clipping occurred. To read
a long report whole, pass `offset=0`, then `offset=report_next_offset` until it
is null; each page also reports `report_total_chars` and `report_offset`. Each
page reruns the script, so read only as far as you need: the summary sections
come before the full diff.

A nonzero exit from the script, such as an unknown `base`, returns `ok: false`
with the script's stderr as `error` and its `exit_code`.

### `check_encoding(files?, limit?, offset?) -> dict`

Verify BOM rules per `general-rules.md`:

- `.txt` files must have **no** BOM
- `localisation/*.yml` files **must** have a BOM

Pass `files` for a targeted scan; without it, walks the standard subdirs
(`common/`, `events/`, `history/`, `interface/`, `localisation/`).

Returns `{ok, checked, total, returned, truncated, violations: [{file,
expected, actual}], counts}`. Requested `files` that do not exist are listed in
`missing`. Read failures are listed in `unreadable`. If none of the requested files
can be read, the call returns `ok: false`. An empty `files=[]` checks nothing.
`limit` (default 200) and `offset` (default 0) paginate violations while
`checked` and `counts.violations` remain full-scan totals.

### `fix_lint(fixer, path?, content?, offset?, fix_indent?, collapse_comment_alignment?) -> dict`

Apply an upstream lint fixer **in-memory** and return the fixed text. The
`Millennium-Dawn/tools/linting/fix_*.py` scripts only run in pre-commit, so
hook-less edits bypass them; this tool closes that gap without breaking the
read-only rule — the caller writes the returned `txt` back via Edit/Write.

- `fixer`:
  - `styling` — spacing around `=`, comparisons and braces, and one newline at
    the end. With `path` it also re-indents by brace depth (upstream's
    `--fix-indent`), which clears the indentation errors of `validate`. Files
    outside `common/`, `events/`, `history/` and `music/` keep their indentation.
  - `loc_yaml` — tabs, smart quotes, `key:0 "v"`, `key:"v"`, indent, unescaped
    quotes.
  - `line_endings` — CRLF→LF.
  - `log_ids` — log lines that name another focus, decision, idea or event
    option than the one they are in, and `[X.GetName]` where `GetTag` belongs or
    the reverse (the mod logs countries by tag and states by name). `summary` is
    `{log_ids, log_getters}`. Covers `common/` and `events/`.
  - `changelog` — what `merge_changelog.py --fix` does to the top version:
    one entry format with a closing period, no duplicates
    (`summary.duplicates_removed`), untagged entries first, then by tag.
    Conflict markers are an error.
  - `event_option_logs` — remove effect-free option log lines with the upstream
    detector; requires an `events/` path and refuses logs sharing a physical
    line with other source.
  - `cleanup_or` — upstream `tools/cleanup_or.py`: drop single-condition `OR`
    wrappers, then `AND` wrappers outside an `OR`/`NOT`; `summary` is
    `{or_blocks, and_blocks}` from upstream's detectors, which report only the
    outermost redundant `AND` at each spot, so use `changed`, not `fixes`, to
    tell whether text changed.
- `fix_indent`: `styling` only. Defaults to on for `path` and off for `content`,
  which can be a fragment without its enclosing braces. Pass `true` when
  `content` is a whole file.
- `collapse_comment_alignment=true`: `styling` only, upstream's flag of that name.
  One space before a comment at the end of a line, and `===` in comments becomes
  `---`.
- `content`: text to fix — no file access at all. `path`: mod-relative
  source when `content` is omitted; always required for `log_ids` and
  `event_option_logs` (scope is path-based). `loc_yaml` accepts `.yml` only (its tab→space rewrite
  corrupts `.txt`), `styling` and `cleanup_or` accept `.txt` only, and
  `changelog` accepts `Changelog.txt` only. `cleanup_or` also refuses a `path`
  with a `resources`, `.git` or `.claude` component (`ok: false`), even with `content`.
  It keeps CRLF when the input had any, as upstream does, and leaves a file
  with nothing to simplify as `changed: false` whatever its line endings.

Returns `{ok, fixer, file, source, changed, fixes, summary, warnings, txt,
txt_bytes, txt_returned_bytes, txt_truncated}` plus `had_bom` when the source
had a UTF-8 BOM (preserve it when writing `.yml`). `txt` is omitted when
nothing changed, and clipped when oversized; never write clipped content back.
To get a long result whole, pass `offset=0` and call again with
`offset=txt_next_offset` until it is null; each page also reports
`txt_total_chars` and `txt_offset`, and the pages joined are the fixed file. `summary` holds per-type
counts from upstream's own detectors (`loc_yaml`'s `missing_close_quote`, for
example, is detected but not auto-rewritten, so `fixes` can exceed actual
changes). Invalid UTF-8 input is rejected with a byte offset rather than fixed
around.

---

## Analysis

### `find_focuses(tag?, has_prereq?, mutex_with?, kind?, limit?, offset?) -> dict`

Predicate search over the focus index. Filters are AND-combined.

- `tag` — id starts with `<tag>_` (case-insensitive)
- `has_prereq` — focus lists this id in any prerequisite group
- `mutex_with` — focus lists this id in its `mutually_exclusive`
- `kind` — `focus_tree`, `shared_focus`, `joint_focus`
- `limit=200`, `offset=0` — paginate the match list. Numeric strings and
  floats are normalized; negative values clamp to an empty/first page.

Returns `{ok, partial, skipped_files, skipped_records, partial_errors_total,
partial_errors, partial_errors_truncated, total, returned, count, truncated,
matches: [{id, file, line, kind}]}`.

`partial=true` means the index or a deep reparse could not evaluate one or more
files or indexed records. Valid matches are still returned. `partial_errors`
contains at most 20 file and reason entries; `partial_errors_truncated` marks
additional omitted details.

### `find_country_tags(query?, limit?, offset?) -> dict`

Search the country-tag universe by an optional case-insensitive substring. Returns
paginated `{id, kind, file, line}` matches (country tags also include their country
file in resolver responses).

### `find_characters(query?, limit?, offset?) -> dict`

Search character definitions by an optional substring.

### `find_traits(query?, limit?, offset?) -> dict`

Search country and unit leader traits by an optional substring.

### `find_scripted_effects(query?, limit?, offset?) -> dict`

Search scripted effect definitions by an optional substring.

### `find_scripted_triggers(query?, limit?, offset?) -> dict`

Search scripted trigger definitions by an optional substring.

Definition searches return `total`, `returned`, `truncated`, and a
budget-guarded `matches` page.

### `find_references(kind, target, limit?, offset?, snippet_chars?, files_only?, action?) -> dict`

Reverse-lookup: every place a focus / event / decision / idea / loc-key /
sprite / flag / variable / country tag / character / trait / scripted effect /
scripted trigger / AI strategy / scripted GUI is referenced.

- **`kind`** — one of `focus, event, decision, idea, loc, sprite, flag, variable,
  country_tag, character, trait, scripted_effect, scripted_trigger, ai_strategy, scripted_gui`.
- **`limit=100`**, **`offset=0`** — pagination over the match list.
- **`snippet_chars=120`** — per-match snippet length.
- **`files_only=True`** — collapse to a unique file list with hit counts (much
  smaller for hot loc keys; default cap is 100 KB scan budget — see source).
- **`action`** — keep only the matches with this label (see below). The counts
  still cover every match.

Every kind reads all of the mod's script: the `.txt` files in `common`, `events`, `history`,
`interface`, `map`, `music`, `portraits`, `tests` and `tutorial`, and those in the three `gfx`
folders with script (`army_icons`, `interface/equipmentdesigner`, `train_gfx_database`). Sprites
are also looked up in `.gui` and `.gfx` files, loc keys and variables in `.gui` files and in the
English localisation.

What counts as a use, outside comments and running text:

- **Loc keys, sprites, country tags, scripted effects and triggers**: the whole name, wherever it
  stands. A scripted effect or trigger also needs its `=`.
- **Variables**: where script sets, changes, checks or reads one, such as
  `set_variable = { X = 5 }`, `check_variable = { X > 5 }`, `factor = X`, `var:X`, `array^X` and
  `[?X]` in a text. A text, picture, flag or focus with the same name does not count.
- **The other kinds**: the name after a keyword that takes it (`has_decision = X`,
  `relative_position_id = X`), in a list (`add_ideas = { X }`, `random_events = { 100 = X }`), as
  `token:X`, or in `common/synchronized_dynamic_tokens`.

Each match carries an `action`, judged from the keyword in front of the target:
`adds` (`add_ideas`, `set_country_flag`, `activate_mission`, `recruit_character`, `traits = { }`),
`removes` (`remove_ideas`, `clr_*_flag`, `clear_variable`, `retire_character`), `swaps`
(`swap_ideas`, including the `add_idea` and `remove_idea` inside it), `changes` (`modify_*_flag`,
`add_to_variable`, `add_to_array`), `checks` (`has_*`, `is_*`, `can_*`, `check_variable`, `tag`,
`original_tag`, a prerequisite's `focus`), `fires` (`*_event`, `random_events`, a border war's
`on_win`), `other` (`relative_position_id`, `trait`, `decision`, ...) and `mention` (the bare id:
loc, sprites, scripted definitions and calls, most uses of a country tag, a variable that is read,
and an event's own definition). Every answer has `by_action` and `by_keyword`, the counts over all
scanned matches, largest first; `by_keyword` skips mentions. A filtered answer also echoes
`action`.

`line` is the line with the name, also when its keyword opened the block further up. An event's own
definition is listed at the line where its block opens.

Returns `{ok, kind, target, total, returned, truncated, scan_truncated, by_action,
by_keyword, matches}` or, with
`files_only`, `{..., mode: "files_only", total_files, files_returned, files}`. A page over
the response budget keeps the matches (or files) that fit. Advance `offset` by
`returned` or, in `files_only` mode, `files_returned`. If a single snippet is too
large, the match includes a shorter snippet and `snippet_truncated: true`.

**Performance.** Each call re-walks the script folders (so added and
removed files are always seen) but reads file contents through a stat-keyed
in-process cache (`analysis/text_cache.py`): a file is re-read only when its
`(mtime_ns, size)` changes. The cache is memory-only, stops inserting when full, and is bounded by
`MD_MCP_TEXT_CACHE_BYTES` (default 128 MB; `0` disables it). Files that do not
contain `target` as a literal substring skip the regex entirely, which is exact
because every pattern embeds the escaped target. Short, hot targets (a loc key like
`USA`) hit many files, so they benefit least. On Millennium Dawn, with 7,700 files to look
through, a rare name takes about a quarter of a second and one with thousands of uses 0.5 to 1.5.

The internal **scan budget** caps how many matches the scanner accumulates
before bailing. `scan_truncated=True` means the response is incomplete; raise
`limit` or set `files_only=True` for hot targets.

### `find_unreferenced(kind, file, limit?, offset?, include_hits?) -> dict`

Which names a file defines are never referenced anywhere else. One call replaces a
grep loop with `find_references` per name.

- **`kind`** — `idea`, `scripted_loc`, `scripted_effect`, or `scripted_trigger`.
- **`file`** — mod-relative path of a `.txt` file (the submod copy wins). Absolute
  paths, paths outside the mod, missing files, and other extensions return
  `{ok: false, error, kind, file}`. A file with no definitions is `ok: true`, `total: 0`.
- **`limit=200`**, **`offset=0`** — slice the `unreferenced` name list.
- **`include_hits=True`** — adds `hits: [{name, count, samples}]` for the referenced
  names, sliced by the same `limit`/`offset`. `count` is one per name per line.
  `samples` holds at most 3 `{file, line, snippet}` entries (snippet capped at 120
  characters). If the lists overflow the 100 KB budget, each is cut to the same length and
  `limit` reports it, so the next page starts at `offset + limit`.

Returns `{ok, kind, file, total, referenced, unreferenced_total, returned, offset,
limit, truncated, unreferenced}`. `total` is the number of names analysed and
`referenced` is a count. `truncated` is true when any returned list has more.

Only the mod and the submod are scanned, never vanilla, and a file a higher-priority
root also has is read from that root only. If a selected scan file cannot be read or
a scan directory cannot be traversed, the tool returns `{ok: false, error, kind, file}`
instead of incomplete counts.

A name that nothing uses but that is still not safe to delete goes in `allowlisted`
instead of `unreferenced`, with `allowlisted_total`. Both keys appear only when there is at
least one such name:

- An idea in a slot of `common/idea_tags`, such as a law, a company or a military spirit.
  The player and the AI can pick it without any script.
- A scripted effect or trigger that `validation_config.json` lists under
  `validate_unused_scripted`: engine hooks such as `DIPLOMACY_*_ENABLE_TRIGGER`, pending
  work, whole files.

**`idea` and `scripted_loc`** follow the mod checkout's finders in `tools/analysis/`,
`find_idea_references.py` and `find_scripted_loc_references.py`. Their patterns decide what
counts as a use, and a checkout without them gets the server's copy of those. The server
adds the uses that the finders miss. A file that does not parse is an error.

- Ideas come from the idea index. A name counts in an idea command such as
  `has_idea = X`, inside a block such as `add_ideas = { ... }`, as `token:X`, and in the
  lists of `common/synchronized_dynamic_tokens`. `remove_ideas = tribute_idea_[THISTAG]`
  matches every name starting with `tribute_idea_`. The definition itself never counts.
  Searched: every `.txt` under `common`, `events` and `history`.
- Scripted loc names are the `name = X` of the `defined_text` blocks in the file. `[X]` counts,
  alone or after a scope as in `[ROOT.X]`, in every `.txt/.gui/.gfx/.yml` under `common`, `events`,
  `history`, `interface` and `gfx/interface`, and in the localisation of every language.
  Where the finder looks for the bare name (`events`, `interface`, focuses, decisions,
  scripted effects and GUIs, on_actions), a whole-word `X` counts too.
- A name in a comment counts for both kinds.

**`scripted_effect` and `scripted_trigger`** have no upstream finder. Names come from the
scripted effect or trigger index for `file`; a file the index failed to parse is an
error. A reference is any of these, outside comments, and a name's own definition line
never counts. Searched: every `.txt` under `common`, `events`, and `history`, the set
`validate_unused_scripted` scans.

- What `find_references` counts: the name (bare or quoted, not part of a longer word or
  dotted path) followed by `= {` or `= value`, not inside a string.
- `custom_effect_tooltip = name` or `custom_trigger_tooltip = name`.
- A `meta_effect` / `meta_trigger` template that can expand to the name, in a file that
  uses one: `set_leader_[TAG]` counts for `set_leader_ABC`, compared without case. This
  is `validate_unused_scripted`'s rule, and it errs toward "referenced".

**Performance.** Files are read through the shared text cache
(`MD_MCP_TEXT_CACHE_BYTES`). The `scripted_loc` kind reads every language of the localisation,
which does not fit in the cache, so each call takes about four seconds on Millennium Dawn. The
other kinds take one to three.

### `focus_graph(tag, detail?, focus_ids?, node_limit?, edge_limit?, include_nodes?, include_edges?) -> dict`

Prereq/mutex DAG for a tag's focuses, with **four detail tiers**:

- **`detail="summary"`** (default) — `{node_count, edge_count, roots, cycles,
  dangling_prereqs, external_prereqs, sample_node_ids}`.
- **`detail="ids"`** — adds `nodes: [{id, line, kind, file}]` and `edges: [{from, to, kind}]`.
- **`detail="full"`** — full per-node metadata (x, y, cost, icon or icons, prereqs, mutex,
  ai_will_do). Always combine with `focus_ids=[...]` or `node_limit` for big tags.
- **`detail="paths"`** (requires `focus_ids=[...]`) — per focus: an approximate
  completion set through its prerequisite closure, `estimated_days` (7 days per
  cost point, focus rush, cheapest prerequisite chain per OR group, shared
  prereqs counted once, missing cost counted as 10), the `chain` in completion
  order, and the focus's `ai_will_do` summary. This is a static estimate; it
  does not simulate dynamic availability or predict whether the AI will select
  the branch. The set is a greedy estimate, not a proven minimum: every found
  entry has `estimate_approximate: true`. It prefers OR members that avoid a
  mutually exclusive pair. Entries add `mutex_conflicts` when a pair remains,
  `unresolved_prereq_groups` when every member of a group is missing, and
  `estimate_unreliable` for a prerequisite cycle or an exhausted budget.

`ids` and `full` return up to `node_limit=100` nodes and `edge_limit=500` edges.
If the page exceeds the budget, nodes get priority over edges. Check `nodes_returned`,
`nodes_truncated`, `edges_returned` and `edges_truncated` before using a partial graph.
`cycles`, `dangling_prereqs` and `external_prereqs` are computed from the whole tree.

`dangling_prereqs` lists prerequisites that no focus file defines. A prerequisite with
another tag, such as a shared focus, is in `external_prereqs: [{focus, prereq, file, line}]`.
It is not a node of the graph and does not count in `node_count`, but `cycles` and the
paths follow it and count its days.

### `check_refs(tag?, files?, kinds?, limit?, offset?, counts_only?) -> dict`

Scoped cross-reference audit: parses the files in scope, extracts every
outbound reference the indexes can resolve, reports the dangling ones with
file:line sites. The "audit this file and tell me what's broken" query —
validators can't be scoped to a file, and `resolve_*` is one id per call.

- **Scope** — `files=[...]` (mod-relative, any script type) or `tag=` (the
  tag's prefix-matched focus files).
- **`kinds=[...]`** — subset of `focus` (prereqs, mutex, relative_position_id,
  has_completed_focus, complete_national_focus), `event` (country_event /
  news_event), `idea` (add_ideas / remove_ideas and friends; an advisor's
  `idea_token` counts as an idea), `sprite` (icon / picture: the name itself,
  then the names HOI4 makes of it in that folder, such as `GFX_decision_<name>`
  for a decision and `GFX_idea_<name>` for an idea; `.dds`/`.tga` file paths are
  skipped), `loc` (`<focus_id>` + `<focus_id>_desc` for every focus defined in
  scope, plus custom_effect_tooltip), `decision`, `country_tag` (`original_tag`,
  `tag`, `change_tag`, `target_tag`, `tag_to_check`; aliases from
  `common/country_tag_aliases` count as tags; scope keywords
  `ROOT`/`FROM`/`PREV`/`THIS`/`OWNER`/`CONTROLLER` and dotted `var:` /
  `event_target:` references are skipped — `set_cosmetic_tag` carries a
  cosmetic-tag *name*, not a country tag), `character` (including recruitment,
  retirement, promotion and `is_character`), `trait` (including leader effects and
  non-scientist trait lists; MIO traits in `complete_mio_trait` and its like, and
  the trait that `relative_position_id` names in an MIO file, are looked up among
  the MIO traits), `scripted_effect` (only direct calls whose key is
  in the index), `scripted_trigger` (same caveat). Omitting `kinds` runs all
  of these. `duplicate_icons` (focuses in one file sharing an icon id) runs
  only when named.
- An icon written as a block is checked too: each sprite in a focus's
  `icon = { GFX_a = { <triggers> } GFX_b = yes }`, and the `value` or `key` beside a
  `trigger`.
- Opt in to `mio` for organization `include` targets, `mio:ID` scopes and
  values, and literal `has_military_industrial_organization` and
  `is_military_industrial_organization` targets. `scripted_gui` and
  `ai_strategy` check literal assignments (`scripted_gui = ID`, `ai_strategy = ID`,
  `has_ai_strategy = ID`). The `id` inside an `ai_strategy = { ... }` directive
  names its target, not a strategy definition, so it is not checked.
- Unresolved refs are deduped by (kind, id) with `count` and up to 3 `sites`
  (`{file, line, via, referrer}`).
- A name that script completes while the game runs, such as
  `tribute_idea_[ROOTTAG]`, `var:x` or `tag = original_tag`, cannot be looked up.
  `counts[kind].dynamic` counts them. They are in neither `checked` nor
  `unresolved`.
- **`limit=200`**, **`offset=0`** — paginate the unresolved list. `-1` returns
  it in full, guarded only by `enforce_budget`.
- **`index_errors`**: present only when the index behind a selected kind
  (`focus`, `event`, `idea`, `sprite`, `decision`, `trait`, `scripted_effect`, or
  `scripted_trigger`) could not read or parse some files:
  `{kind: {total, sample: [{file, error}], truncated}}`, with at most 5 samples
  per kind. `counts[kind].incomplete` is then `true`. The kind's unresolved refs
  stay in `unresolved` but are unconfirmed: the definition may sit in a file the
  index dropped. For the two scripted kinds the cost is the other way round, since
  a call into a dropped file is never seen, so it cannot be flagged. Unrelated to
  `parse_errors`, which lists scope files that failed to parse.
- `not_checked` lists what no index covers yet: `country_flags`, `variables`,
  `scripted_effects`, and `scripted_triggers`. The two scripted kinds stay
  there because a direct scripted call is only audited when its key is
  already in the index — so misspelled calls can never be flagged, and
  wrapper forms (`call_scripted_effect`, `evaluate_scripted_trigger`,
  `run_*`) aren't HOI4 effects/triggers at all. `vanilla_indexed: false`
  warns that vanilla-defined ids (ideas especially) will show as unresolved
  when `HOI4_PATH` isn't configured. `vanilla_manifest: true` means
  vanilla-only sprite ids were resolved from the committed
  `vanilla_sprites.txt` manifest instead.

`kinds=["duplicate_icons"]` adds `total_duplicate_icons`,
`returned_duplicate_icons`, `duplicate_icons_truncated`, and (unless
`counts_only=true`) `duplicate_icons: [{icon, focuses: [{id, file, line}]}]`,
one group per icon id reused within a focus file. It is opt-in because reuse
is common: `05_usa.txt` has 163 groups, about 49 KB. Icons are compared
case-insensitively. Only the `icon` of the focus itself is read, with every sprite
it can show, so icons that its effects set are skipped. The list shares `limit` and
`offset` with `unresolved`, and its `counts` entry reports focuses with an
icon as `checked` and groups as `unresolved`. If the response budget cuts the
list, `duplicate_icons_dropped` and `size_truncated` are set and the totals
remain.

Returns `{ok, scope, files_scanned, kinds_checked, not_checked,
vanilla_indexed, vanilla_manifest, counts: {kind: {checked, unresolved,
dynamic?, incomplete?}}, total_unresolved, returned, truncated, unresolved: [...],
index_errors?}`. `files_scanned` counts the files that parsed. Missing and
unparseable files are listed in `parse_errors`. If no requested file could be
parsed, the call returns `ok: false`.

### `focus_layout(tag?, file?, include_positions?, limit?, offset?) -> dict`

Focus tree geometry. `files_scanned` counts the files that parsed. If none of
the requested files can be parsed, the call returns `ok: false` with `parse_errors`.
Resolves every focus to absolute grid coordinates by walking
`relative_position_id` chains, then reports what only shows up in-game otherwise:

- **`collisions`** — two+ distinct focuses at the same resolved cell.
- **`spacing_warnings`** — static same-row pairs less than two grid columns apart.
- **`chain_errors`** — `missing_relative` (target doesn't exist),
  `cyclic_relative`, `missing_xy`, `nonfinite_xy` (relative-coordinate overflow),
  `duplicate_definition`, and `missing_shared`.
  `missing_relative` is reported per referring focus; an unresolvable focus is
  reported once, not once per descendant. Errors include source line and
  assembled-tree identity.
- **`duplicate_definitions`** — present only when an id is duplicated within
  an assembled tree, with tree and file provenance; ambiguous definitions do
  not resolve. When present, `duplicate_definitions_total` and
  `duplicate_definitions_truncated` support the same `limit`/`offset` paging.
- **`bounding_box`** — the tree's extent.
- **`include_positions=True`** — per-instance `{id, x, y, relative_to, tree,
  file, line, dynamic}` coordinates, with `positions_total`, `positions_returned` and
  `positions_truncated`. Positions take the room the other lists leave; a page over the
  response budget keeps the positions that fit.

Scope by `tag=` (prefix-matching focuses within assembled trees) or `file=`.
With `tag=`, collisions and spacing are checked against every focus in the
tree, including imported shared focuses, and reported when at least one focus
matches the tag. A file request without shared-focus imports parses only that file. When imports
exist, every file that defines a shared or joint focus is parsed too (29 on the
real mod); their own trees are not merged. `limit` and `offset` page each list.
Fractional coordinates are preserved. Positions influenced by `allow_branch` ancestry or
`offset` are marked `dynamic`; dynamic positions are excluded from static
collision checks. Independent trees are resolved separately.

### `suggest_focus_position(parent, file?, count?, below?) -> dict`

Free grid slots for a new focus placed under `parent`. The row is `below` rows
under the parent (default 1); columns are tried nearest first (0, +1, -1, +2,
...), up to 60 on each side. A slot is free when no focus in that row is less than
two columns away, so a new focus there adds no `focus_layout` collision or
spacing warning. Each suggestion is kept clear of the ones before it.
`count` (default 3, at most 20) is how many to return.

Returns `{ok, parent, file, trees, parent_position, suggestions, children_total,
children}`. Each suggestion gives the absolute `x`/`y` and what to write in the
focus: `relative_position_id = parent`, `x = relative_x`, `y = relative_y`.
`children` lists up to 50 focuses that already require the parent, with their
positions. A `hint` appears when the row has fewer free slots than asked.

The tree comes from the parent's indexed file, or from `file=`. A shared or
joint focus is checked in every tree that imports it (or one of the shared
focuses it requires) with `shared_focus = X`, and `trees` names them. That can
take several seconds for a shared tree imported by dozens of countries (about
7 s for the EU tree on Millennium Dawn); pass `file=` of one importing tree to
check that tree only. A parent whose position does not resolve returns
`ok: false`; `focus_layout` names the chain error.

### `render_focus_tree(tree?, file?, tag?, country?, completed?, date?, focus_ids?, region?, margin?, hide_branches?, highlight?, labels?, format?, scale?, ref?, limit?) -> dict`

Draws one assembled focus tree the way the MD VSCode extension's focus preview
does, so an agent can look at a layout or hand it to its user. It writes the
picture to disk and returns the paths, not the image:

- **`format`**: `png` (default), `html`, or `both`. The PNG is for the agent:
  `Read` the returned path to see it. The HTML page is self-contained (icons
  embedded as data URIs, hover titles with id, position, and `file:line`) for
  opening in a browser or sharing.
- **Choosing the tree**: `tree=` (focus_tree id), `file=`, or `tag=` (the tree
  holding most of the tag's own focuses). A tag or file that holds only shared
  focuses (USoE, for example) answers `ok: false` with `shared_roots` and the
  `trees` that import them, paged by `limit`.
- **`country`, `completed`, `date`**: the scenario that decides which `offset`
  blocks apply and which conditional icon shows. They are checked as in
  `focus_overlap_scenarios`: a 2-4 character tag, at most 200 completed ids,
  and a real calendar date in `YYYY.M.D` form. The decision is made by the
  mod's own evaluator, `tools/analysis/focus_overlap_report.py`, loaded from the
  configured mod root. It decides `tag`, `original_tag`, `has_completed_focus`
  (against `completed`), `date` (against `date`), `always`, `AND`, `OR`, `NOT`,
  `hidden_trigger` and `custom_trigger_tooltip`. `has_focus_tree` is decided
  against the tree being drawn, since a country has one focus tree. Anything
  else (`has_game_rule`, flags, scripted triggers) is unknown: that offset does
  not apply and is counted in `offsets.unevaluated`. As in that evaluator, an
  offset with no trigger applies. Without `country`, the tree's own `country`
  block decides when it names a single tag; `country_source` says which. With
  no country at all, `tag` and `original_tag` tests are unknown too. When the
  mod checkout has no such script, or one without the functions used, the
  render still works with no offsets applied, `offsets.evaluator` is null, and
  a warning says why.
- **Cropping**: `focus_ids` (ids or globs such as `USoE6*`) crops to their
  bounding box plus `margin` cells; `region=[min_x, min_y, max_x, max_y]` crops
  to grid cells. Without either, the whole tree is drawn.
- **`hide_branches`**: ids or globs to hide, with every focus that one of
  their prerequisite groups no longer allows (the preview's branch rule). Use
  it for rival branches that never show together, such as `POTEF001` beside
  the USoE tree.
- **`highlight`**: ids or globs outlined in yellow, for example the focuses a
  branch moved.
- **`ref`**: a git revision (`HEAD`, `origin/main`) to read the focus files
  from, for before and after pictures. Localisation and icons always come from
  the working tree.
- **`labels`**: `both` (id and English name, the preview's default), `name`,
  `id`, or `none`. A label wraps into the room up to the nearest focus on either
  side of its row (at most three slots wide), at spaces first and then after
  `_`, `.`, `/` or `-`. It takes at most three lines, and a cut line ends in
  `...`; with `both` the id keeps up to two of them. The HTML page shows the full
  id and name on hover. PNG labels use a system font with accented letters
  (Arial, DejaVu Sans or Liberation Sans), falling back to Pillow's own font,
  which covers ASCII only. **`scale`**: 0.1 to 2, default 1. Any scale is
  lowered to keep the PNG within 8192 px a side and 40 M pixels (an explicit one
  with a warning); a view that would need less than 0.1 is refused for PNG, so
  crop it or use HTML. Below 0.75 a warning says the PNG labels are too small to
  read. `region` may span at most 1000 cells a side.

Drawing follows the extension: 96x130 px slots; icons centred 18 px above the
slot middle and clipped to their slot; prerequisite lines from the parent's
centre that turn half a row from the parent toward the child, solid `#88aaff`
for a single prerequisite and dashed for an OR group; red lines between mutually
exclusive focuses; every branch shown unless hidden. A whole-tree view keeps a
spare column on each side for the outermost labels. Fallbacks differ from the
preview in small ways: labels wrap instead of running into their neighbours, an
unresolvable icon is a grey square, a conditional icon with no holding condition
shows its first choice, and focuses whose position cannot be resolved (missing
x/y, a missing or cyclic `relative_position_id`, a duplicate id) are left out
and counted as `unresolved`.

The response carries `outputs` (`png` and/or `html` paths), `bytes` (their
sizes), `image` (pixel size and scale), `tree`, `country`, `scenario`
(`completed` count and `date`), `source`
(`working tree` or the ref), `region`, `focuses` counts (`in_tree`, `rendered`,
`hidden`, `unresolved`, `highlighted`), `icons` (`resolved`, `missing`,
`failed`, `no_icon`, samples), `offsets` (`evaluator`, `applied`,
`unevaluated`, sample), `warnings` (patterns that matched
nothing, a lowered scale, an empty region, an HTML page over 15 MB), and a
`hint`. A whole-tree HTML page embeds every icon and can reach 10 to 20 MB on
the largest trees; crop for something smaller to share.

Files go to `<cache_dir>/renders/`, named after the tree, country, and source
plus a hash of the arguments, so repeating a call overwrites its own output.
Every write goes through a temporary file and a rename, so a reader never sees a
partial file. Decoded icons are cached under `renders/icons/`, keyed by texture
path and modification time; a damaged entry is decoded again. Nothing prunes
`renders/`; delete it whenever you like. The first call after the server starts
also pays for loading the localisation and gfx indexes. PNG output and icons
need Pillow (`pip install -e '.[render]'`); without it, `format="png"` returns
an error and HTML uses grey squares.

### `focus_overlap_scenarios(file, tag, completed?, date?, include_positions?, region?, adjacent?, limit?, offset?) -> dict`

Read one explicit focus-tree `.txt` file from the mod or configured submod and
evaluate its same-cell overlaps for the supplied country tag and optional
completed-focus/date scenario. The tool never guesses a file, tag, or current
game date. `region="x0,x1,y0,y1"` restricts overlaps and any included positions
to the inclusive coordinate bounds; `adjacent=True` also returns immediately
neighboring visible focuses in each row within that region. `limit`/`offset` page
collision groups, optional visible positions, adjacent pairs, and diagnostics.
Diagnostics include duplicate ids, unknown trigger results, and missing or cyclic
relative-position chains.

This is the upstream helper's approximate tri-valued evaluation, not a full
engine simulation: unknown offset conditions are left unapplied and unknown
`allow_branch` conditions keep a focus visible; other unknown condition
statements are also reported as uncertain. The upstream parser keeps the first
definition of a duplicate focus id, and unresolved relative chains produce
partial coordinates. Reports label that uncertainty and include
total/returned/truncated counts. Missing or unsupported upstream
helpers, invalid paths, and invalid scenarios return `{ok: false, error}`.
When the helper can decide `has_focus_tree`, the country's tree is the file's
own `focus_tree` id, as in the helper's CLI, and `scenario.focus_tree` reports
it. A file with no tree or several, or an older helper, leaves those tests
unknown.
The file is read-only and checked for balanced Paradox syntax before the
upstream scan. The MCP parser's focus ids are compared with the helper's parsed
ids; compact or otherwise unrecognized definitions are refused instead of
reported as empty results. Dates must be valid calendar dates; quoted focus ids
are refused because the upstream helper strips their quotes. Oversized lists are
cut to one length with explicit truncation metadata.

### `diff_summary(base?, kinds?, with_ids?, limit?, offset?) -> dict`

Structured branch diff vs `base` (default `main`), like `git diff base...HEAD`:
only what the branch changed since it left `base`. A shallow clone needs the
commit where that happened.

- **`kinds=[...]`** — restrict to specific content kinds (focus/event/...).
  `kinds=[]` matches no kinds; omit it for an unfiltered diff.
- **`with_ids=False`** — skip per-file ID diff (much faster; doesn't re-parse
  both revisions).
- **`limit=200`, `offset=0`** — page `files`. Only the returned page is read and
  parsed for IDs, so later pages cost only their own files. `total_files` +
  `counts_by_kind` stay accurate regardless. Values below zero are treated as
  zero; keep paging from `offset + files_returned` while `truncated` is true. A
  page over the response budget is cut to the files that fit, and `files_dropped`
  counts the others.

Returns `{ok, base, total_files, files_returned, offset, counts_by_kind, truncated, files}`.
Each file record is `{path, status, kind, added_ids?, removed_ids?, old_path?, id_diff?}`.
For renames, `path` is the new path and `old_path` is the base path. If a Git read
or parser fails, `id_diff` contains `base_error`, `head_error`, or `error`, and no
ID delta is reported for that file. Deleted focus, event, decision, and idea files are
read where the branch left `base`, and every ID they defined is reported as `removed_ids`.
Invalid bases and Git failures return `{ok: false, error, error_msg?}`.

### `changelog_preflight(base?, limit?, offset?) -> dict`

Check the committed `base...HEAD` diff (`base="main"`) in the overlay if set,
otherwise the mod. `required` indicates game changes. `changelog_changed` says
whether `Changelog.txt` changed. `has_entry` requires a new bullet under the
first version heading. Moving, reformatting or duplicating an existing entry
won't count. `misplaced_entries` counts new bullets outside that version.

`fix_would_change` and `duplicates_removed` preview `merge_changelog.py --fix`
in memory. The tool never edits the file. `items` pages restricted paths
(`non_english` localisation and `resources`), new and misplaced entries, then
unified diff lines for the fix. `limit=20` and `offset=0` affect only the page,
not the counts. `ok` means the check ran, not that the branch met the rules.

### `tick_audit(tag?, list?, cadence?, tree?, node_limit?, limit?, offset?, flamegraph?) -> dict`

Run upstream `tools/analysis/tick_audit.py` in an isolated subprocess. The
summary reports indexed counts, per-cadence totals, timed-decision/event-loop
counts, and a paginated sample of recurring hooks. `tag` filters the hook
sample to that country and global hooks; `limit=20` and `offset=0` page it.
Returns `{ok, tag, totals, cadences, timed_decisions, event_loops, event_fires,
total, returned, truncated, hooks}`. Each hook sample includes file/line,
work-unit counts, and counts of referenced effects/events. Subprocess failures
and timeouts return `{ok: false, error}`.

`list=hooks|events|decisions` replaces the hook sample with structured rows
derived from the same upstream report the CLI renders (never colored CLI
text), paginated by the existing `limit`/`offset` and returned as
`{ok, tag, list, cadence, totals, total, returned, truncated, rows}`. Hook rows
are `{file, line, cadence, scope}`; event rows are
`{id, cadences, scopes, def_location}`; decision rows are
`{name, timer_field, timer_value, bucket, recurring, file, line}`. `cadence`
filters list rows and, when `list` is omitted, the summary hook sample and
cadence map. It uses the upstream `CADENCES` (daily, weekly, monthly); any
other value is rejected with `{ok: false, error}`, as is any `list` outside
`hooks|events|decisions`. The unfiltered summary shape is unchanged when
`cadence` is omitted.

`tree=true` additionally builds the call tree of `tick_audit.py --tree`, so every
`total` is the full cost of its branch, also when nodes are cut. It adds
`{tree, node_limit, node_count, tree_truncated}` to the summary or list
response. `node_limit=100` caps the returned tree. Upstream resets its own
node budget on every hook, so the response is pruned to that cap. A tree that is
too big for the response is pruned further, and `node_limit` reports the cap used.

`flamegraph=true` writes the upstream interactive HTML to
`<cache_dir>/renders/tick_audit.html` and returns `flamegraph_path` and
`total_ops`. This uses the full upstream tree, not the filtered hook sample
or the `node_limit` preview. The weights are static operation counts, not
measured timings. Only `tree=true` includes tree nodes in the response.

### `tick_spot_check(files, scope?, limit?, offset?) -> dict`

Run upstream deterministic spot checks in an isolated subprocess for the
explicit changed-file list. An empty list is rejected to avoid upstream's
empty-list default to a broad scan. Findings and diagnostics are paginated
with independent totals. Older checkouts without `scan_spot_checks` return
`{ok: false, unsupported: true, error}`. Inputs must be existing regular `.txt`
files inside the mod root; directories, symlinks, and unsupported paths are
refused before the upstream scanner runs. The same analysis is available as
the explicit-only `lint(checks=["tick_spot_check"], files=[...])` check.

### `estimate_gdp(tag) -> dict`

Run upstream `tools/analysis/estimate_gdp.py` for exactly one country tag. It
loads GDP ideas and matching state histories in an isolated subprocess; it
does not calculate all-country rankings. Returns `{ok, tag, gdp_total,
gdp_per_capita, population, population_m, states, overall_productivity,
breakdown}`, where `breakdown` contains buildings, healthcare, agriculture,
and resources. A missing tag or subprocess failure returns `{ok: false,
error}`.

### `calculate_days(year, month, day) -> dict`

Calculate a date's day offset from 2000 using the arithmetic ported from the
upstream interactive `calculate_days.py`: 365 days per year, February has 28
days, and leap years are not applied. Rejects years before 2000 and invalid
months/days. Returns `{ok: true, days}` or `{ok: false, error}`.

`tick_audit` and `estimate_gdp` run via an isolated subprocess with a timeout;
these blocking analyses use the bounded worker pool so they do not block
unrelated requests. `calculate_days` is plain arithmetic and runs in process.
None of them write to the mod or vanilla installation. List-bearing responses
enforce the normal output budget.

### `event_load(tag?, window?, threshold?, limit?, offset?) -> dict`

Run upstream `tools/analysis/event_load.py` in an isolated process. Returns
per-year scheduled delivery totals and busiest-window counts, with event
details paginated by `limit`/`offset` independently within each year.
`flagged_years` lists the `{year, busiest_window}` of each year at or over the
threshold; that year's events are in its `years` entry, which is marked
`flagged`. `years` retains all annual summaries so later event pages remain
reachable; if the events are too many for one response, every year gets a shorter
page. Defaults are USA, a 45-day
window, threshold 3, limit 20, and offset 0.

### `summarize_game_log(path, top?, limit?, offset?, countries?, since?, until?) -> dict`

Run upstream `tools/summarize_game_log.py` read-only for one explicit absolute
`.log` or `.txt` path. Returns JSON parity for session, categories, active
countries, conflicts, politics, annexations, economy, and inflation. `top` caps
ranked countries; optional `countries` requests country deep dives and `since`
and `until` apply the upstream date filters. `limit`/`offset` page conflict,
politics, annexation, economy, inflation, and country-detail maps. If they do not fit
one response, all are cut to the length that `limit` then reports.
After resolving symlinks, the file must be under the mod root, the configured
`uploads_dir` (`MD_MCP_UPLOADS_DIR`), or `Paradox Interactive/Hearts of Iron IV/logs`
under `~/Documents` or Linux's `~/.local/share`. Relative paths, escapes, other
extensions, missing files and logs without parsed MD entries return
`{ok: false, error}`. This analysis runs through the bounded worker pool so
unrelated requests can continue.

### Uploaded run outputs

Each reader below takes one absolute file path under the same roots as
`summarize_game_log`. Set `MD_MCP_UPLOADS_DIR` to the directory holding the run
if it lives elsewhere. The game's `save games` directory is not allowed by
default. Both the supplied path and the symlink target must have the right
extension. Logs (`.log` or `.txt`) can be up to 256 MiB. Saves (`.hoi4`) can be
up to 512 MiB and must start with `HOI4txt` (`save_as_binary=no`).

Each call runs in a read-only subprocess with a 120-second timeout. No tool
launches the game, searches for the latest run or writes a report folder.
`limit` (default 10, maximum 100) and `offset` (default 0) page `rows` within
the selected section. `total`, `returned` and `truncated` describe that page.
Advance by `returned`, since the byte budget can shorten a page. `ok` means
that the reader ran, not that the run passed.

#### `focus_pacing(path, section?, gap_days?, max_gaps?, limit?, offset?) -> dict`

Page `countries` (default), `gaps`, `completions` or `unattributed` lines.
`verdict` and `gap_count` cover the whole log. Defaults count gaps longer than
90 days and allow zero. Windows span the first and last tagged monthly benchmark.
Without save snapshots a gap does not prove that a country was idle.

#### `content_coverage(path, tag, section?, limit?, offset?) -> dict`

Compare a tag's logged content with the mod's focus, decision and event scripts.
`counts` reports coverage and missing input directories by kind. Page `never_fired`
(default), `fired`, `fired_not_found` or inferred event `namespaces`. A hit counts
log lines, not unique completions.

#### `economy_trend(path, section?, inflation_above?, months?, limit?, offset?) -> dict`

Page country `years` (default), `sustained_inflation` streaks or `world`
quartiles. The default threshold is inflation above 10 percent for 12 consecutive
months. Missing months break a streak. `status` is `pass`, `fail` or
`insufficient_data` for the whole log.

#### `benchmark_report(path, section?, limit?, offset?) -> dict`

`world` (default) pages monthly world totals from `game.log`, excluding the
upstream default observer tag and a likely partial final month. `errors` groups
`error.log` messages by shape with counts and examples, dropping known noise
from the mod's `validation_config.json`.

#### `script_test_report(path, section?, min_runs?, limit?, offset?) -> dict`

Read one `tests_*.log`. Page `tests` (default), `failures` with logger values,
`inconclusive` test names or `didnt_run` entries by bundle. `min_runs` defaults
to one resolution per test. `verdict` is `pass`, `fail` or `inconclusive`.

#### `inspect_save(path, tag, section?, limit?, offset?) -> dict`

Read a country's politics and economy variables and page its owned `states`
(default) or `resources`. Returns parsed fields, not the raw country block.

#### `save_structure(path, limit?, offset?) -> dict`

Page top-level section names and starting lines. The reader checks quotes and
braces through the end of the file even when the page is full.

#### `save_integrity(path, limit?, offset?) -> dict`

Check country blocks and state owners. Returns the file size, country and owner
counts, final brace depth and `valid`. Page the reported problems in `rows`.

### `focus_reward_audit(tag, section?, limit?, offset?) -> dict`

Run the mod's static `focus_reward_audit.py` for one country. The default
`section="branches"` returns each root's focus count, min/max reward ranges,
and counts of forks and stacking warnings. Don't add branch totals together:
a focus can appear under more than one root. `section="focuses"` returns
individual rewards and conditional estimates. No game log is needed.

`limit=10` and `offset=0` page `rows`. `focus_count`, `branch_count` and the
count of `ideas_not_found` cover the whole report. `total`, `returned` and
`truncated` refer to the selected section.

### `ai_path_report(tag, section?, limit?, offset?) -> dict`

Run upstream `tools/analysis/ai_path_report.py` for one country. `section` may
select a report section (`rule`, `wiring`, `owners`, `matrix`, `graph`, `plans`,
`rewards`, `mechanics`, or `government`); omit it for all sections. `limit` and
`offset` page every list independently. `pagination` gives `lists`, how many
lists the report holds, and `partial`, the total, returned count and truncation of
each list that did not come back whole, keyed by its path such as `matrix.rows`.
A list missing from `partial` is complete. If the report is too big for one response, every
list is cut as if `limit` had been smaller. Subprocess errors and invalid country
tags return `{ok: false, error}`.

### `validation_timing_summary(content, limit?, offset?, include_steps?) -> dict`

Summarize one supplied GitHub Actions timing export or an array of exports.
The JSON content is parsed in memory with the upstream timing parser; no paths,
GitHub calls, or export-file reads are accepted. Groups preserve the upstream
compatibility key, including revision, metadata, workload, and job/step shape.
Only completed successful samples with usable metadata and complete timings
enter descriptive summaries. Every metadata value is labeled user-supplied and
unverified. A group needs three compatible samples to meet the minimum-sample
rule; a paired cache-baseline claim needs three matching cold and three warm
samples. These thresholds establish no performance gain by themselves.
`limit`/`offset` page samples and groups; `include_steps` opts into bounded
step details. Input and output sizes are capped.

---

## Generators — return strings, never write

All generators return `{"txt": "...", ...}` containing the paradox-script
text. The agent uses Edit/Write to place the content; the server never writes
to mod files. Caller-supplied script and localisation content is guarded by
`enforce_budget`; an oversized response sets `size_truncated` and reports
dropped keys instead of exceeding the MCP response cap.

`generate_focus`, `generate_event`, `generate_decision`, `generate_idea`,
`generate_gfx_entry` and `generate_loc_stub` return `ok: true` with their
text, or `{ok: false, error}` for input that would produce broken script:
an id, tag, namespace, icon or picture that is not a plain identifier
(letters, digits, `_ . -`; a decision `icon` may also be a block), a sprite
name or texture path with quotes or line breaks, a raw script argument (`available`,
`completion_reward`, `modifier`, an option's `effects`, and the rest) that
does not parse on its own, an unknown field in an event option, a negative
focus cost, an event number below 1, a GFX kind other than `spriteType`,
`frameAnimatedSpriteType`, `corneredTileSpriteType` or `textSpriteType` (any
case), `frames` below 1, or a loc `lang` that is not an `l_<language>` header.

### `standardize(content?, path?, content_type?, offset?) -> dict`

Run the upstream standardizer in memory and return `{ok, txt, changed, kind}`.
Provide `content=` with `content_type=focus|event|decision|idea|mio|technology|history|localisation`, or provide a mod-relative `path=` and omit `content_type` to detect the kind: a `.txt` path by its location, a `.yml` path as localisation. Exactly one of `content` or `path` is required. The output is BOM-free. The tool never writes files; `txt_truncated=true` means the returned text must not be written back.

Start at `offset=0`. Repeat the same request with `offset=txt_next_offset`
until `txt_next_offset` is null, then join the pages in order. `txt_offset`
and `txt_total_chars` count characters. `txt_bytes` counts the whole output;
`txt_returned_bytes` counts this page. Every partial page, including the last,
has `txt_truncated=true`. Never write a single partial page back.

The line-based formatters can drop fields from one-line blocks. For changed
scripts, `standardize` returns `ok: false` without `txt` if either side fails
to parse or a key count falls at a block path. `dropped_total` counts losses;
`dropped_keys` lists up to 20 paths such as `focus_tree/focus/id`.
This check ignores scalar values, order and `log` lines. It allows the
formatter to combine certain focus and MIO blocks and consolidate `add_ideas`.
It also allows the removals upstream makes on purpose: a focus reward, gate or
`mutually_exclusive`, a decision effect, or an idea's `on_add`/`on_remove` that
is empty or holds only `log` lines. Any other empty block still counts.
It does not distinguish sibling blocks with the same path.

Localisation results add `categories` and, for input with a BOM, `had_bom`.
See [`standardize-localisation.md`](./standardize-localisation.md) for the
category scan, its limits, and the BOM contract.

### `rename_focus_ids(focus_file, tag, loc_file?, path?, limit?, offset?) -> dict`

Read-only plan for renaming a country's focus IDs with the pure helpers of
upstream `tools/standardization/rename_focus_ids.py` (run in an isolated
subprocess with a 300 s timeout; the script's file-writing entry point is
never called). `focus_file` is a mod-relative focus `.txt` (or a path inside
a configured submod overlay) and `tag` is the 2-4 character country tag.

Plan mode returns `{ok, tag, focus_file, focus_changed, loc_file,
loc_changed, mapping, mapping_count, mapping_total, mapping_returned,
mapping_truncated, changed_total, limit, offset, total, returned, truncated,
files}`. `mapping`
lists only IDs that change (`mapping_total` of them; `mapping_count` counts
all upstream entries, including aliases and unchanged IDs). The same `limit`
and `offset` apply to both lists. Keep paging while `mapping_truncated` or
`truncated` is true. `files` lists every changed file as
`{path, root, replacements}` (`root` is `mod` or `submod`; `replacements`
counts the ID occurrences the rename actually changes). The scan covers
`common/`, `events/`, `history/`, and `interface/` for `.txt/.gui/.gfx/.mod`
files across the mod and submod roots, with submod files shadowing base files
at the same relative path; vanilla is never read. Scanned files must resolve
inside their root; links pointing outside the scan roots are refused
without being read, links inside are treated as their resolved files, and
a link whose target leaves the four scan trees or loses its supported
extension is refused without being read. A selected `focus_file` or
`loc_file` that a higher-priority content root shadows at the same relative
path, even by a file outside the scan set, a dangling link, or a directory,
is refused without a plan or preview; select the shadowing overlay copy
instead.
Unchanged files stay out of the
plan, matching the upstream write list. Empty mappings and duplicate
normalized IDs return the upstream error text. With `loc_file=` (a `.yml`
path) localisation keys join the plan. If the page exceeds the budget, both
lists are cut to one length and `limit` reports it: the next page starts at
`offset + limit`.

`path=` fetches one planned file's full new text instead of the page list:
`{ok, tag, path, root, kind, changed, txt, txt_bytes, txt_returned_bytes,
txt_truncated}`. Script text keeps the file's own bytes (any UTF-8 BOM
character and CRLF endings survive); localisation text is returned BOM-free,
`had_bom` reports the input's BOM, and every changed localisation notes that
upstream writes the file back with a UTF-8 BOM; add one if the input lacked
it. Here `offset` pages the text instead: each page reports `txt_total_chars`,
`txt_offset` and `txt_next_offset`, and the pages from `offset=0` up to a null
`txt_next_offset` join to the whole file. A single page with
`txt_truncated=true` must not be written back.

### `transform_content(transform, content?, path?, mapping?, tag?, action?, content_type?, offset?) -> dict`

Run one of the upstream maintenance transforms against `content` or the mod
`.txt` file at `path` (give exactly one) and return `{ok, txt, changed, summary}`
without writing files. With `path`, a BOM and CRLF endings survive, and paging a
long file does not resend its text with each call. `transform` may be
`apply_ai_path_weights` or `logging_tool`. Completed upstream sweeps
(`strip_idea_allowed_gates`, `strip_dynmod_tag_gates`,
`add_idea_equipment_bonus_instant`) are no longer shipped. For `logging_tool`, use
`action=add|remove` and `content_type=focus|event|idea|decision|technology`.

`apply_ai_path_weights` needs `mapping` and `tag`. It replaces only the path
modifiers that name the tag, so a tag that fits nothing in the mapping is
`ok: false`. As in the script's command line, so is a shared focus file, and so is
a result that a second run would change again. A mapping line without a value is
reported with its number.

Text output over the budget is clipped; never write one clipped page back. To get
it whole, pass `offset=0` and call again with `offset=txt_next_offset` until it
is null, then join the pages.

### `generate_focus(id, tag, x?, y?, ...) -> dict`

Scaffold a `focus = { ... }` block. Optional fields: `x`, `y`, `cost`, `icon`,
`relative_position_id`, `prerequisites`, `mutually_exclusive`,
`search_filters`, `available`, `completion_reward`, `ai_base`, `title`,
`description`.

`x` and `y` default to `0` and `1`, a child directly under its
`relative_position_id`. Focus frames are wider than they are tall, so the
convention is 2 apart on x for siblings and 1 apart on y for tiers. Go wider
only when the user asks.

`icon` takes a sprite id. A full `GFX_...` id, such as one from
`resolve_sprite`, is kept as is. A bare suffix gets `GFX_` prepended. Omit it
for `GFX_placeholder_focus`.

`search_filters` defaults to `FOCUS_FILTER_POLITICAL`. Some countries have
filters of their own, such as `FOCUS_FILTER_ISRPOLIT`; pass those together with
a generic one. The mod lists both in `.claude/docs/search-filters.md`.

`completion_reward` gets a `log` line in front. Without a reward the block is
left out, because the mod's validators reject a block that only logs. The
events' options and the decisions' effect blocks below work the same way.

Returns `{txt, loc_yml_keys: [{key, value}, ...]}`. The loc rows are stubs
the agent should add to the country's `_l_english.yml`. A placeholder title is
the id without the `tag` in front.

### `generate_event(namespace, number, kind?, ...) -> dict`

Scaffold a `country_event`/`news_event`/`state_event` block.

`picture` follows the same rule as the focus `icon`: a full `GFX_...` id is
kept as is and a bare suffix gets `GFX_` prepended. Only news events require
a picture. They default to `GFX_news_press_conference`. Other events omit
`picture` unless you supply it.

`trigger` is written for a triggered-only event too, since the game checks it
each time the event fires.

`options` is a list of `{label?, effects?, ai_chance?, name?}`: the button
text, raw script, the AI's base weight, and the localisation key, `<id>.a`,
`<id>.b` and so on by default. Any other field is refused. Omit `options` for
one "Continue" option.

Returns `{txt, namespace_directive, loc_yml_keys}`. If the file is new, prepend
`namespace_directive` (`add_namespace = isr`) before the event blocks.

### `generate_decision(id, ...) -> dict`

Scaffold a decision. Goes inside an existing `<category> = { ... }` container.

`icon` is emitted verbatim, unlike the `GFX_` normalization applied to focus
`icon` and event `picture`. Upstream `validate_decisions.py` checks a bare
value `X` as `X`, `GFX_decision_X`, or `GFX_X`; it checks a full `GFX_` id
verbatim. This generator never strips or adds a prefix. Omit `icon` for
`icon = generic_decision`.

`tag` adds `allowed = { original_tag = TAG }`. Leave it out when the category
already has that check, as a country's own category does: the `decisions`
validator rejects the second one. `ai_base` is the base weight in `ai_will_do`,
1 by default.

### `generate_idea(id, ...) -> dict`

Scaffold an idea. Goes inside `ideas = { <category> = { ... } }`.

`picture` is also emitted verbatim. Upstream `validate_ideas.py` checks
`GFX_idea_<picture>`, so use a bare suffix such as `international_treaty2` to
match that validator. A full `GFX_...` id is not stripped; the validator checks
`GFX_idea_<full-id>`. Omit `picture` for `picture = WIP_idea`, the mod's picture
for ideas without art. The `ideas` validator reports it (`missing-idea-icon`)
until you replace it.

`allowed` and `available` belong in a category that has a slot. The mod rejects
them in `country`, so `tag` does not add an `allowed`. To keep an idea in a slot
to one country, pass `allowed="original_tag = FRA"`.

### `generate_gfx_entry(name, texturefile, kind?, frames?, legacy_lazy_load?) -> dict`

Scaffold a `spriteType = { ... }` entry. Goes inside `spriteTypes = { }` in a
`.gfx` file.

### `generate_gfx_merge(texture_dir, gfx_file, prefix, kind?, frames?, legacy_lazy_load?, protected?, limit?, offset?, include_file?) -> dict`

Scan a texture directory and merge it into an existing `.gfx` file using the
same merge rules as `Millennium-Dawn/tools/gfx_entry_generator.py`: unchanged
entries stay byte-identical, texturefile changes replace in place, new names
are appended, orphans are reported and never deleted. The server never writes.
Duplicate blocks are removed by their exact source spans. Block metadata and
the outer closing brace are read structurally, so quoted strings and `#`
comments cannot supply names, texture paths, braces, or block declarations.

An existing entry counts in every sprite kind and with or without quotes around
its name and path. When its texture has moved, only the path changes, so its
frames, borders and animations stay. A sprite without a `texturefile`, such as a
progress bar with two textures, is left alone. Its name is not offered again.

Sprite *naming* is not ported. Upstream hardcodes a rule per content generator,
so you pass `prefix` and it applies to the whole directory.

- **`prefix`** — required, prepended to each stem unless the stem already
  starts with it. Match the target file or the merge inverts: `goals.gfx`
  stores bare stems (`prefix=""`), `MD_eventpictures.gfx` stores `GFX_`-
  prefixed ones. Get it wrong and every existing entry reads as orphaned and
  every scanned file as new.
- **`kind`** / **`frames`** / **`legacy_lazy_load`** — for new entries, with the
  same values as in `generate_gfx_entry`.
- **`protected`** — sprite names that must not be updated (e.g. vanilla
  `GFX_goal_unknown`).
- **`limit=100` / `offset=0`** — paginate `txt` and the `new` / `changed` /
  `orphaned` / `deduped` / `conflicts` / `scan_duplicates` lists. Totals stay
  accurate. A page that is too big for the response is cut to fewer names, and `limit`
  in the result is the number used: go on at `offset + limit` while `truncated` is true.
- **`include_file=True`** — also return `file_txt`, the complete merged
  document. Large files (`goals.gfx`) will trip the output budget and drop it.

`txt` is the sprite blocks for the `new` names on this page, so paging it and
paging `new` stay in step. If `gfx_file` is missing or empty, `txt` is a full
`spriteTypes = { ... }` document instead: page 0 carries the header and the
last page the closing brace, so appending the pages in order rebuilds the file.
A nonempty file with no closed `spriteTypes` root returns
`{ok: false, error: "gfx_file has no spriteTypes block"}` and does not append.

A stray quote is refused the same way, so it cannot hide an existing sprite and
produce a duplicate. A string that never closes, anywhere in the file, returns
`error: "gfx_file has an unterminated string at line N"`. `N` is the line where
the first string that crosses a line opens, or where the unclosed one opens if
none does. That is the stray quote unless a valid multi-line string comes
earlier in the file. Two stray quotes that pair up and swallow a `spriteType` or
`spriteTypes` block return
`error: "gfx_file has a multi-line string that hides a sprite block at line N"`,
where `N` is the line where that string opens. Escaped quotes, quotes inside `#`
comments, and closed multi-line strings that hide no sprite block are not
refused. A stray quote that hides only a `name` or `texturefile` line inside one
block is not detected.
`changed` entries include a replacement `txt` for in-place Edit.

Returns `{ok, txt, new, changed, orphaned, deduped, conflicts, scan_duplicates,
would_write, exists, scanned, offset, limit, ...}` plus a `*_total` per list.

### `generate_missing_loc(focus_ids?, event_ids?, lang?, limit?, offset?, bom_prefix?, file?, target_file?) -> dict`

Generate an English YAML stub for missing localisation keys associated with
selected focus and event ids. Existing keys are excluded. Event titles,
descriptions, and option names are read from the indexed event source. Every
`title`/`desc` counts, including triggered `{ trigger = { ... } text = KEY }`
variants. Hidden events need neither. `[Scripted]` loc calls and literal text,
such as a quoted title, are skipped.
Unsupported structured keys are reported as partial output. It returns text only and never writes
mod files. `complete` is true only when every requested id resolved and `txt`
holds every missing key; otherwise `partial` is true with unresolved,
read-failure, or paging details.

`limit` must be positive. `returned` counts the keys in `txt`. While `truncated` is true, continue at
`offset=next_offset`. Later pages have no header or BOM, so the joined pages are
one file. Get every page before writing any: a written key is no longer missing,
so a later offset would skip others. When `limit` asks for more than one response
holds, `loc_yml_keys` is left out first (`loc_yml_keys_dropped`), then the page
gets shorter and `txt_truncated` is true.

The additive `file=` route scans supported focus, event, idea, decision, or
decision-category source files. `target_file=` optionally names a localisation
file; keys already present there are skipped, existing targets produce an
append-ready body without a header or BOM, and a missing/new target produces a
new-file header and BOM. Paths are resolved inside configured mod roots. This
route is read-only and returns bounded text for explicit review and writing.
Ideas and decisions with `name = X` need `X` and `X_desc` rather than keys of their
own, and `desc = X` on a decision names its description key. `hidden_ideas` need none.
A direct `is_ai = yes` in `allowed`, `visible` or `available` excludes the decision
or the whole category. Nested conditions don't count.

### `generate_loc_stub(keys: [{key, value}], lang?, include_header?, bom_prefix?) -> dict`

Build a localisation YAML stub.

- **`lang="l_english"`** — language tag prefix.
- **`include_header=True`** — emit the `l_english:` line.
- **`bom_prefix=True`** — prepend the UTF-8 BOM. Use for **new** files only;
  existing files already have a BOM.

When one response cannot hold every key, `txt` has the first `returned` of `total`
and `truncated` is true. Pass the rest in another call with
`include_header=False` and `bom_prefix=False`, and append its `txt`.

### `check_attribution_labels(content, limit=50, offset=0) -> dict`

Check supplied text for explicit attribution labels using the upstream
`check_ai_attribution` classifier. This is report-only: it does not infer
authorship, inspect paths or Git state, enforce policy, or change files. The
response includes paged line numbers and rule names without echoing the text.
`content` is limited to 1 MB of UTF-8, and the tool reports unsupported when
the upstream classifier API is unavailable.

---

## Resources (`md://` URIs)

Resources stream **raw paradox-script text**, not JSON. Use for verbatim
quotation, comparison, or rewrite via Edit. They share the index layer with
the resolvers but slice the source text by token position so comments and
whitespace are preserved.

| URI | Returns |
|---|---|
| `md://focus/{focus_id}` | The full `focus = { ... }` block, or `shared_focus`/`joint_focus` variant. |
| `md://event/{event_id}` | The full event block (`country_event` / `news_event` / etc.). `event_id` is `namespace.number`. |
| `md://decision/{decision_id}` | The full `<decision_id> = { ... }` block. |
| `md://idea/{idea_id}` | The full `<idea_id> = { ... }` block. |
| `md://loc/{key}` | The localised value (just the string, not the YAML line). |
| `md://sprite/{name}` | The full `spriteType = { ... }` block (or variant kind). |

An unknown id is a resource-not-found error (`-32602`) whose message names it, such as
`Focus 'x' not found`. A stale index or an indexed file missing on disk is a resource
error (`-32603`) with the reason.

`{focus_id}`, `{key}`, `{name}` are path-safe — URL-encode embedded slashes or
spaces. (HOI4 IDs by convention don't contain either.)

---

## Calling tools from Python (debugging)

The tools are plain functions. To call one without the MCP server, see
[Direct tool calls](./development.md#direct-tool-calls-bypass-mcp).
