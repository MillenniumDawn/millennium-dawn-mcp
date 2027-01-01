# Indexes

How the server caches paradox-script structure so the warm-path tool calls
are dict lookups rather than filesystem walks.

The design is ported from `MD-VSCode-Utility-Tool/src/util/indexCache.ts` —
mtime+size invalidation, a persistent cache, lazy build. Same lessons apply.

## Two tiers

**In-process** (RAM): `GenericTxtIndex._by_file` (relpath → records) and
`_by_key` (id → record). Populated lazily on the first `ensure_fresh()` call.

**Persistent** (disk): `<cache_dir>/v<N>/<name>.manifest.json` plus the data,
either one `<name>.data.json` (small indexes) or one shard per contributing
file under `<name>.data/` (`sharded = True`, used by localisation). Survives
server restarts; rebuilt incrementally. See [Sharded cache](#sharded-cache).

The cache dir defaults to `<mod_root>/.md-mcp-cache/`. Override via
`MD_MCP_CACHE_DIR` (use this when the mod checkout is on a read-only mount).

## Invalidation

For each contributing file, the manifest stores `[mtime_ns, size]`. On
`ensure_fresh()`:

1. Stat every current contributing file.
2. Diff against the persisted manifest:
   - **stale** — known file whose `(mtime, size)` moved
   - **removed** — known file now missing
   - **added** — new file not in the manifest
   - **unchanged** — safe to reuse
3. Reparse only `stale + added`, plus any "unchanged" file whose cached data is
   missing or unusable (the data file failed to load, or the file's entry is not a
   valid record list; keyed records are also checked for non-null, hashable primary
   keys so a malformed cache cannot crash the rebuild). Healthy entries and known parse
   errors stay cache hits, and the reparse repairs + repersists the payload. Drop
   `removed`. Keep the rest of `unchanged` from cache.
4. Write the new data + manifest back, atomically (`.tmp` rename). Data is
   written first, manifest last, so a crash in between reads as stale (re-parse)
   rather than as trusted half-written state.

### Incremental `_rebuild`

The first `ensure_fresh()` of a process builds `_by_file`, `_by_key` and
`_duplicates` from scratch (from the cache plus whatever was reparsed). Every
later refresh is **incremental**: only the keys that appear in a changed file —
in its old records or its new ones — are recomputed. For each such key the
contributing files are rebuilt from `_duplicates[key] + [winner file]`, minus the
changed files, plus the changed files' new records, sorted by relpath; the last
one wins, exactly as in a full rebuild (so removing a shadowing file un-shadows
the earlier definition). Untouched entries are reused as-is, and the maps are
swapped in as new dict objects so concurrent readers never see a half-patched
index. `tests/test_index_sharding.py` checks the result against a from-scratch
rebuild after random edit/add/remove sequences.

**Why size alongside mtime?** Same-second rewrites can leave mtime unchanged
on filesystems with second-granularity timestamps; the size check catches
this. Lifted directly from `indexCache.ts`.

## In-process debounce

```python
class StaleCheck:
    def __init__(self, ttl_seconds: float = 2.0): ...
```

Inside a single agent turn the same tool may be called several times. `StaleCheck`
suppresses re-stat for 2 seconds. Past that, `ensure_fresh()` re-stats. Cold
startup always stats (the `_loaded` flag wasn't set yet).

## Parallel build

`GenericTxtIndex._parse_parallel` dispatches the per-file parser to a
`ProcessPoolExecutor` (multiprocessing). It falls back to serial under two
conditions:

1. Fewer than 4 files to parse (pool startup would dominate).
2. `MD_MCP_SERIAL_PARSE=1` is set.

The second flag is **critical for `md-mcp serve`**: forking from inside the
stdio loop deadlocks because workers inherit the parent's stdin/stdout. The
`serve` subcommand sets it at startup so the server's incremental updates
stay serial. The CLI subcommand `md-mcp build-index` doesn't set it, so cold
builds get the full parallel speedup (~6 s vs ~30 s on the real mod).

`ensure_fresh()` pauses garbage collection while it rebuilds
([`util/gc_pause.py`](../src/md_mcp/util/gc_pause.py)). Parsed trees and records have no
reference cycles, so a collection frees nothing but still walks every one of them.

The fork context is preferred (`fork` on POSIX) over `spawn` because `spawn`
re-imports the whole package per worker — multi-second overhead. Falls back
to `spawn` on Windows.

## What's indexed

| Index | Subdir | Primary key | Notes |
|---|---|---|---|
| `FocusIndex` | `common/national_focus/` | `id` | Detects `focus_tree`, `shared_focus`, `joint_focus`. |
| `EventIndex` | `events/` | `id` (namespace.n) | Tracks file-level namespaces too. |
| `DecisionIndex` | `common/decisions/` | `id` | Excludes category files. Stores category, timing, cost and gates. |
| `DecisionCategoryIndex` | `common/decisions/categories/` | `id` | Top-level categories, gates and icons. |
| `MioIndex` | `common/military_industrial_organization/organizations/` | `id` | Includes generic templates. Inheritance is resolved at lookup. |
| `AiStrategyIndex` | `common/ai_strategy/` | `id` | Top-level strategies and enable gates. |
| `ScriptedGuiIndex` | `common/scripted_guis/` | `id` | Windows inside `scripted_gui`, bindings and potential calls. |
| `IdeaIndex` | `common/ideas/` | `id` | Stores category + slot. |
| `GfxIndex` | `interface/` | `name` | Sprite name → texture path. |
| `CountryTagIndex` | `common/country_tags/` | `tag` | Tag → country-history path. |
| `CharacterIndex` | `common/characters/` | `id` | Character definitions. |
| `TraitIndex` | `common/country_leader/`, `common/unit_leader/` | `id` | Country + unit leader traits. |
| `ScriptedEffectIndex` | `common/scripted_effects/` | `id` | Scripted effect definitions. |
| `ScriptedTriggerIndex` | `common/scripted_triggers/` | `id` | Scripted trigger definitions. |
| `OnActionIndex` | `common/on_actions/` | `id` | Blocks inside `on_actions`. Multiple files can contribute to one action. |
| `TechnologyIndex` | `common/technologies/` | `id` | Blocks inside `technologies`. |
| `DynamicModifierIndex` | `common/dynamic_modifiers/` | `id` | Top-level dynamic modifiers. |
| `ModifierDefinitionIndex` | `common/modifier_definitions/` | `id` | Top-level modifier definitions. |
| `CountryHistoryIndex` | `history/countries/` | `tag` | Country tag from the filename. |
| `UnitHistoryIndex` | `history/units/` | `id` | Shared by `oob` (file stem) and `division_template` (`stem:name`). |
| `LocalisationIndex` | `localisation/**/*_l_<lang>.yml` | `(lang, key)` | Only the configured `loc_langs` (default English); see [Localisation languages](#localisation-languages). Sharded cache. |

Each index is independent — they stat their own subdirs and don't coordinate.

## Vanilla content

When `vanilla_path` is set, every index also walks the vanilla subdir. The
relative path in `_by_file` is preserved (`common/national_focus/USA.txt`)
regardless of which root the absolute path lived under; `_resolve_root(rel)`
finds the right base on demand.

The indexes hold only what the game loads. A `replace_path = "events"` line in
the mod's `descriptor.mod` hides the vanilla files directly in `events/`, but not
those in its subfolders. The same line in a submod's descriptor hides the mod's
files too. A localisation key in a `replace` folder wins over the same key
outside one, in whichever root the files are.

Vanilla content **doubles** the cold-build cost on a big install. It's opt-in
via `HOI4_PATH` or `hoi4_path` in the config file.

## Cache versioning

Each index has `cache_version: int`. Bump it when the on-disk schema changes
(adding fields to the cached record, changing key semantics). Old `v<N>/`
directories are simply ignored; users can blow them away manually.

Event, scripted effect and scripted trigger caches use v4. Focus, idea and
decision use v5. Localisation uses v6. For the sprite cache version, see
[`GfxIndex.cache_version`](../src/md_mcp/indexes/gfx.py).

Indexes backed by the Paradox parser also include a parser generation in the cache
name, currently `-parser368`. This invalidates old parser-derived records and errors
once on upgrade, including records that were silently misparsed. The generation and
per-index version are independent parts of the cache identity: changing either causes
a rebuild. Localisation uses its own parser and retains its existing cache names.

```
.md-mcp-cache/
├── v5/                           (focus v5)
│   ├── focus-parser368.data.json
│   └── focus-parser368.manifest.json
├── v6/                           (localisation v6)
│   ├── loc-en.manifest.json      one cache per language set (loc-en, loc-de_en, ...)
│   └── loc-en.data/              sharded: one JSON file per contributing .yml
│       ├── MD_GCC_membership_l_english.yml-3fa9c1…json
│       └── ...
└── ...
```

JSON (not JSONL) was chosen for simplicity — atomic rewrite is straightforward,
and cross-language inspection / corruption diagnosis with `jq` is trivial.

Loc cache v3 changed meaning twice over (only the configured languages are
indexed; data is sharded), so v2 caches are ignored. Loc cache v4 rebuilds
persisted values after localisation escape decoding changed. Loc cache v5 files
keys under the filename language instead of the header language. Loc cache v6 adds
values with bare quotes inside.

## Sharded cache

A monolithic `data.json` is rewritten whole on every change. For localisation
that is 40 MB / 232 k records for English alone, so a one-file edit used to cost
about 1.8 s and the cache would reach ~400 MB with all 10 languages. An index
sets `sharded = True` to store one shard per contributing file instead:

```
<cache_dir>/v<N>/<name>.data/<basename>-<sha256[:16] of relpath>.json
{"relpath": "localisation/english/x_l_english.yml", "records": [...]}   # + "error" when tracked
```

- **Edit** — only the shards of `stale + added` files are written; `removed`
  files' shards are deleted. Other shards keep their mtime.
- **Startup** — only shards for files present in the manifest are read.
- **Corrupt or missing shard** — unreadable JSON, wrong shape, or a `relpath`
  that doesn't match (digest collision) reads as "no data": that one file is
  re-parsed and its shard rewritten. Nothing else is touched.
- **Orphans** — a full (first-load) rebuild that saves also prunes any file in the
  shard dir that isn't a shard of a current file (leftovers from a crash, `.tmp`).
- **Parse errors** — a shard with `"records": null` is a file whose parse failed
  (its `error` is kept when the index tracks parse errors).

Indexes that don't opt in keep the single `data.json`. Focus could be sharded the
same way (it already carries per-file errors) but its payload is small, so it
stays monolithic.

## Localisation languages

The real mod has ~10 languages at ~297 files each, and every key's `value` is
cached, so indexing all of them multiplies cache size, startup, and edit latency.
`LocalisationIndex(langs=...)` therefore indexes only the languages in
`Settings.loc_langs`:

| Source | Example |
|---|---|
| default | `default_lang` plus `en` (the fallback is always indexed) |
| env `MD_MCP_LOC_LANGS` | `en,de` or `*` (all) |
| `config.toml` `loc_langs` | `"en,de"` or `["en", "de"]` |

Only files whose `_l_<language>.yml` suffix maps to an indexed ISO code are
collected (`LANG_ISO_TO_SUFFIX`); switching the setting just adds/removes files
from the manifest, so shards for languages that were dropped are deleted.

`resolve_loc(lang=X)` for a language that is **not** indexed still works through
an on-demand scan of `localisation/**/*_l_<X>.yml`: files are parsed with the same
`_parse_loc_file`, kept in memory keyed by their `(mtime, size)`, stat-checked at
most every 2 s, and only the files that moved are re-parsed. Nothing is written to
disk, and parsing is always serial (no fork inside the server). The first lookup
in a language costs about as much as a cold build of that language alone (~2 s for
English); later ones are dict lookups. The English fallback uses the same path, so
it works even when `en` is not indexed. `list_files()` covers indexed languages
only; `list_country_content` walks `localisation/` itself so a country manifest
still lists every translation. A file whose `l_<lang>:` header disagrees with its
filename suffix is selected by the suffix, so it is indexed (or scanned) under the
filename's language rather than the header's.

Localisation values decode `\"`, `\\`, and `\n` in a single pass. A doubled
backslash before `n` therefore resolves to the literal two-character sequence
`\n`; a single `\n` resolves to a line feed. A value with bare quotes inside ends
at the last quote before a trailing `#` comment. Quotes in the comment do not
become part of the translation.

## What the cache stores (and doesn't)

The focus cache stores only the fields needed to locate a focus:

```json
{ "id": "ISR_idf_modernization", "line": 42, "kind": "focus_tree" }
```

Heavy fields (`x`, `y`, `cost`, `prerequisites`, `mutually_exclusive`,
`icon`, …) are **recomputed on demand** from source — they're only needed
when the caller explicitly asks for them via `resolve_focus`. This keeps the
cache file small enough to load and parse in <50 ms cold. The cache also
records [per-file errors](#parse-errors) so callers can distinguish an
incomplete index from a clean search.

The trade-off: the first `resolve_focus` for a file parses that whole file, up to
a second for the largest trees. The [AST cache](./architecture.md#ast-cache) makes
the next one a dict lookup.

## Parse errors

A file that cannot be read or parsed contributes no records. Indexes that set
`track_parse_errors = True` keep the reason instead of dropping it, and
`parse_errors()` returns the sorted `[{file, error}]` list. Seventeen indexes
track errors. Only `CountryTagIndex`, `CharacterIndex`, `TraitIndex` and
`LocalisationIndex` omit them.

- **Messages**: `read failed: <reason>`, `parse failed: <reason>`, `file not found`
  (the file vanished between the directory walk and the parse), or `parser worker
  failed` (a pool worker raised and left no message). Each is cut to 200 characters.
- **Empty is not failed**: a valid file that defines nothing parses to `[]` and has
  no error.
- **Cold start**: the error is stored in the `parse_errors` map of `data.json`,
  next to `files`. An unchanged failed file is neither re-parsed nor reported as a
  worker failure; it reloads with its original message.
- **Warm refresh**: a changed file's old error is dropped and its new result is
  recorded, so breaking a file adds an error and repairing it clears the error. The
  same holds when the repair lands between two server starts.
- **Consumers**: `check_refs` reports `index_errors` per incomplete kind and flags
  `counts[kind].incomplete`; the resolvers that read these indexes add `index_errors`
  to a not-found response. See [`tools.md`](./tools.md).

## Adding a new index

1. In `src/md_mcp/indexes/<name>.py`, inherit `ParsedTxtIndex` for Paradox
   scripts so the cache includes the parser generation. Use `GenericTxtIndex`
   for other formats.
2. Set the class attributes: `cache_version`, `cache_name`, `primary_key`,
   and either `subdir`/`pattern` or `subdirs`/`patterns`.
3. Define a **module-level** function so `ProcessPoolExecutor` can pickle it:
   `(abs_path: str, relpath: str, close_blocks_at_eof: bool = False) -> ParseResult`.
   Pass `close_blocks_at_eof` through to `parse_string` for vanilla recovery. Return
   `ParseResult([...])` for records (`[]` for "no records found") and
   `ParseResult.failed("read" | "parse", exc)` for a failure, then set
   `track_parse_errors = True` on the index (see `event.py`). A parser that
   returns a bare `Optional[List[dict]]` (`None` for "can't parse") still works,
   but its failures are dropped. Have the parser read
   the file and do its own cheap substring check up front (see `event.py`,
   `idea.py`, `gfx.py`) so files that obviously don't contain the record kind
   skip the full parse.
4. Set `parser_fn = staticmethod(_your_parser_fn)` on the class.
5. Add the class to `src/md_mcp/indexes/__init__.py`.
6. Register it in `src/md_mcp/content_registry.py` with `index_class` and
   `index_attribute`. `server.py` builds one instance per attribute; pass it to
   the resolver and analysis tools there.
7. Test: at least cold-build, warm-resolve, and one stale-invalidation case.

## Common operations

```python
from md_mcp.indexes import FocusIndex

idx = FocusIndex(mod_root, cache_dir, vanilla_path)
idx.ensure_fresh()  # cold-build or refresh

idx.resolve("ISR_idf_modernization")  # → {id, file, line, kind}
idx.list_keys()  # → sorted list of all IDs
idx.list_files()  # → sorted list of all contributing files
idx.records_for_file("common/national_focus/MD_ISR_focus.txt")
```

## Performance budget

| Operation | Target | Why |
|---|---|---|
| Cold build (mod only) | < 6 s | Acceptable one-time cost; runs via `md-mcp build-index`. |
| Cold build (mod + vanilla) | < 30 s | Vanilla doubles work. |
| Warm `ensure_fresh()` (no changes) | < 50 ms | Stat-walk only. |
| Warm `ensure_fresh()` (1 file changed) | Target < 200 ms; current disposable-overlay FocusIndex sample was 208-260 ms | Stat + re-parse one file + patch touched keys + write either a shard or the full cache payload. |
| Startup from cache, loc (English) | < 1 s | Read ~300 shards. ~0.65 s (was ~0.9-1.1 s). |
| Single `resolve()` after fresh | < 1 ms | Dict lookup. |

`tests/test_perf.py` exercises cold mod-only builds of six indexes with its own
per-index and combined budgets; it does not assert the table's exact ceilings
or cover the mod-plus-vanilla row. The remaining values are performance targets.
The one-file localisation and focus timings below were measured separately.
Treat regressions as bugs.

### One-file measurements

On MCP main commit `3a5d68cbb64cc0f2de8fac76ef7986cca087f57d` and
Millennium-Dawn main commit `b6bea58f93cd416e69fc42e91e77cfe833778b88`, a
temporary cache and disposable overlay were used while the full MD checkout
remained read-only. The index used the full checkout as its base corpus, but
the edited file was a copy in an overlay that shadows the corresponding base
file. These timings therefore measure an overlay edit, not an edit to a real
mod file. After its initial build, three update cycles were timed. Before each
cycle, a comment was appended to the same copied overlay file;
`StaleCheck.force_next()` forced the next stat pass without waiting for the
two-second debounce, and `ensure_fresh()` was timed. These were successive edits
to one overlay copy, not three independent trials. The updated file was
reparsed; all cache and overlay writes were under `/tmp`.

- **Localisation:** the overlay shadowed
  `localisation/english/MD_mio_catalog_l_english.yml` (9,377 bytes). The index
  covered 307 English files and 234,298 records. Initial build: 1.683 s.
  Incremental update, three runs: 86.1, 67.6, and 68.5 ms.
- **Focus:** the overlay shadowed `common/national_focus/05_spain.txt`
  (482,597 bytes). The index covered 114 files and 26,245 records. Initial
  build: 4.303 s. Incremental update, three runs: 222.0, 208.5, and 260.0 ms.
  Focus uses a monolithic 1.9 MB cache payload, which is rewritten on update.

Issue #193 records older real-MD benchmark observations: 1,793 ms for
localisation and 673 ms for focus, on MCP commit `d3de458` with Millennium-Dawn
commit `7c95d25`. They are distinct from the current disposable-overlay
measurements above. The commits, environment, and methodology differ, so
compare them only as separate observations, not as a controlled before/after
result.

These measurements describe their stated environments and corpora, not a
general performance guarantee.

## Debugging stale data

```bash
# Blow away the cache entirely.
rm -rf /path/to/Millennium-Dawn/.md-mcp-cache

# Rebuild verbosely.
md-mcp -v build-index --mod-root /path/to/Millennium-Dawn
```

If `resolve_*` returns "indexed file missing on disk", the manifest is
stale-but-not-yet-rebuilt; the next `ensure_fresh()` (within 2s) will fix it.
