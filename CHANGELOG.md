# Changelog

## Unreleased

### Added

- `show_definition(kind, id)` returns the source text of any indexed definition, such as
  a scripted effect, character, idea or MIO, with its file and line range. It replaces a
  `resolve_*` call followed by a file read, and pages long definitions with `offset`.
- `suggest_focus_position(parent)` suggests free x/y slots for a new focus under an existing
  one, nearest column first, clear of the collisions and spacing warnings `focus_layout`
  reports. It gives the `relative_position_id` offsets to write and lists the parent's current
  children. Shared focuses are checked in every tree that imports them.

### Changed

- Parsed trees use slots to reduce memory use. Tokens and symbols remain immutable and hashable.
- Installation now requires Python 3.14 or newer. Python 3.10 through 3.13 are no longer supported.
- `diff_summary` reads every file on a page with one git process instead of two per file.
  A 200-file page on Millennium Dawn took 5.8 seconds, down from 12.4.
- `resolve_loc` takes `keys`, a list, and answers them all in one call with their values,
  files and lines, plus the keys it could not find. Large batches page with `offset`.
- `suggest_focus_position` and `focus_layout` no longer parse unchanged focus files again on every
  call. On Millennium Dawn's shared EU tree, every suggestion after the first takes 0.3 seconds
  instead of 7.
- `transform_content` takes `path`, a mod `.txt` file, in place of `content`, so paging a
  long result no longer resends the whole file with every call.
- `rename_focus_ids` plans a rename on Millennium Dawn in about 2 seconds instead of 6. Files that
  name none of the renamed focuses are no longer checked line by line.
- `generate_focus`, `generate_decision` and `generate_event` write log lines that name the
  country with `GetTag` instead of `GetName`, matching Millennium Dawn's log convention.
  State events use `GetID`. Operative events keep `GetName`.
- `find_unreferenced` checks a file of scripted effects or triggers about a third faster.
  Files with non-ASCII text now use the faster word search too, which saves another quarter.
- Index builds and `diff_summary` pause garbage collection while they work. On Millennium Dawn, the
  first localisation lookup after a restart takes about a fifth less CPU time, the first focus
  lookup on an empty cache about 15% less and `diff_summary` about 8% less.
- `find_references` labels each match with what it does to the target (adds, removes,
  swaps, changes, checks, fires) and counts them in `by_action` and `by_keyword`.
  `action="removes"` and the like keep only those matches.

### Fixed

- `focus_graph(detail="paths")` lists the `chain` of a focus with a prerequisite cycle in the
  same order every time. Before, the order could change when the server restarted.
- `generate_missing_loc` returns as many keys as fit in one response, and `next_offset` for the
  rest. Before, a large `limit` gave `returned: 0` next to a full text, or no text at all. Later
  pages leave out the header and BOM, so joined pages are one valid file.
- `generate_missing_loc(file=...)` follows `name = X` on ideas and decisions and `desc = X`
  on decisions. It skips `hidden_ideas` and AI-only decisions and categories. A file with only
  hidden events is answered as complete instead of refused.
- `generate_loc_stub` returns the keys that fit and says how many are left. Before, a list of more
  than about 1,000 keys came back as `ok: true` without any text.
- `generate_gfx_merge` finds existing sprites of every kind, with or without quotes around the
  name and the path. It offered them as new, so the merged file had them twice. When a texture has
  moved, only its path changes, so the sprite keeps its frames and animations. An unknown `kind`
  and zero `frames` are refused. Issue #520.
- Every tool refuses an argument it does not take and lists the ones it does. A misspelt
  argument was dropped without a word before, so `check_encoding(paths=[...])` checked the
  whole mod and `validate(name=...)` ran every validator for five minutes. Issue #471.
- `ai_path_report` answers are about 40% smaller. `pagination` now lists only the lists that
  came back partial, under `partial`, with `lists` counting all of them. Before, it gave page
  counts for every list, including the many returned whole, and dropped them first when an answer
  went over budget. Issue #473.
- `event_load` no longer sends each flagged year's events twice. `flagged_years` now lists
  each flagged year and its busiest window; the events stay in that year's `years` entry.
  USA's default answer drops from 21.7 to 14.0 KB. Issue #475.
- `fix_lint` pages long results with `offset`, so the fixed text of a large file, such as a
  focus tree, can be read whole. Before, anything over about 38 KB came back clipped, with no
  way to get the rest. Issue #477.
- `fix_lint` fixes what the mod's own scripts fix today. `styling` re-indents a file by brace depth,
  which clears the indentation errors `validate` reports. `log_ids` also covers ideas, events and
  a country logged by name instead of tag. `changelog` tidies entries and drops duplicates.
  Issue #517.
- `transform_content` and `rename_focus_ids` with `path=` page long text with `offset`, so a
  whole country event or focus file can be read back. Before, anything over about 38 KB came
  back clipped, with no way to get the rest. Issue #479.
- `transform_content` with `apply_ai_path_weights` accepts a tag in lower case and refuses a missing
  or wrong one. Before, it answered `ok: true` and left the old path modifiers next to the new
  ones, so both applied. Like the mod's script, it refuses shared focus files and a result that a
  second run would change. A mapping line without a value is named by its number. Issue #518.
- `diff_summary` takes `offset`, so a branch with more than 200 changed files can be listed
  in full, and it reads and parses only the page it returns. Before, the files past `limit`
  were out of reach, and every call parsed the whole diff first. Issue #481.
- `diff_summary` and `changelog_preflight` compare with the commit where the branch left `base`,
  as `git diff base...HEAD` and the mod's CI do. On a branch behind `base` they also reported
  everything `base` had gained since, so a branch could seem to have changelog entries that it
  does not have. Issue #526.
- `review_branch` returns `ok: false` with the script's error when it fails, such as on an
  unknown base, instead of `ok: true` with an empty report. A long report now pages with
  `offset`. Issue #483.
- The generators explain bad input with `ok: false` and an error instead of failing
  with an unexplained tool error, and report `ok: true` on success. Issue #462.
- The generators refuse input that would produce script the game cannot load: an id
  or tag with spaces or braces, a raw script argument with unbalanced braces, an
  unknown GFX kind, zero frames, an event number below 1, or a loc language without
  its `l_` prefix. Issue #463.
- The generators write script that the mod's validators accept. An event option, a focus or a
  decision logs only next to an effect, a decision has an `ai_will_do`, and `generate_idea` adds
  no `allowed` from the tag. A focus gets only the political search filter unless you pass others.
  Before, it also got a filter for its country, which only Israel has. Ideas default to `WIP_idea`.
  News events default to `GFX_news_press_conference`. Other events omit `picture` unless you
  supply it. Issue #519.
- `generate_event` writes the `trigger` of a triggered-only event and the `name` of an option,
  keeps the fraction of an `ai_chance`, and refuses an option field it does not know. All of
  these were dropped without a word. Issue #549.
- `generate_missing_loc` no longer lists literal event text, such as a quoted title,
  as a missing key.
- When the mod root cannot be found, the error names where a bad path came from:
  `MD_MOD_ROOT` once under its own name, and the config file `mod_root` as the
  config file, not as `--mod-root`. Issue #438.
- A wrong `--mod-root`, `MD_MOD_ROOT` or `mod_root` in `config.toml` stops the server with an
  error. It used to look further and to answer for another Millennium Dawn checkout nearby. A
  missing `HOI4_PATH` folder and unknown keys in `config.toml` give a warning, `md-mcp doctor`
  shows `uploads_dir`, configuration errors come without a traceback, and the server tells its
  version (`md-mcp --version`). Issue #528.
- Without Pillow, `render_focus_tree` says `pip install Pillow`. It named `md-mcp[render]`,
  and `md-mcp` on PyPI is another project. Issue #531.
- `standardize` withholds changed scripts if the input or output fails to parse
  or the formatter drops keys, such as fields in a one-line `focus` or
  `country_event` block. Issue #426. It still allows the empty or log-only reward,
  gate and effect blocks the formatter removes on purpose.
- `standardize` pages long output with `offset=`, so whole focus trees and event
  files can be read instead of stopping at the first clipped page. Issue #427.
- Over-budget responses keep empty dict fields instead of dropping them and marking
  them truncated, so `summarize_game_log` no longer reports an empty `economy`,
  `inflation` or `focus_countries` as cut. Issue #437.
- A page that is too big for one response is cut to the rows that fit. Before, a large `limit`
  made the whole list disappear: `find_focuses(limit=5000)` answered `returned: 0` with no
  `matches`. `<list>_dropped` now counts the rows left out, and `limit` in the answer is the one
  used when several lists share a page. Issue #516.
- `rename_focus_ids` lists only the IDs that change and pages them with `limit`
  and `offset`, so large trees no longer push the file list out of the response.
  Issue #428.
- On Windows, country history, order of battle and division template lookups
  no longer include directory names in their IDs. Both history indexes rebuild
  automatically on first use.
- On Windows, `suggest_focus_position` places a focus under a shared focus, `lookup_docs` finds
  skill files, and every `file` uses `/`. Names in any alphabet no longer make a tool fail, and
  `lint` takes more files than fit on one command line. Issue #539.
- `find_references` and `list_country_content` return paths with `/` separators
  on Windows, just as they do on Linux and macOS. Issue #441.
- `list_country_content` finds event files named like `05_china.txt` or
  `Israel_events.txt`. Issue #429.
- `generate_missing_loc` gives the same placeholder focus title for `file=` as for
  `focus_ids=`: the id without its tag, so `ISR_a_new_singapore` becomes
  "A New Singapore" instead of "Singapore". Issue #433.
- File-scoped localisation checks no longer report orphaned tooltips when a
  script outside the scope references them.
- `render_focus_tree` no longer suggests shared roots from tags that only share a
  prefix, such as `USA_` roots for `tag="US"`. Issue #432.
- `focus_graph`, `focus_layout` positions, `find_references` and `lookup_docs`
  keep the part of a large page that fits the response budget. Dropped lists no
  longer count as returned. A long first snippet no longer stalls pagination.
  `check_refs(counts_only=True)` reports zero returned detail rows.
- `focus_graph` looks up prerequisites that belong to another tag, such as shared focuses, instead
  of calling them missing. They are in `external_prereqs` with their file, and cycles and
  `detail="paths"` follow them. Issue #514.
- `render_focus_tree` reuses one output file for the same render whatever `limit`
  is, since `limit` only pages error lists. Issue #440.
- `resolve_focus` and `focus_graph(detail="full")` list every icon of a focus whose icon depends on
  triggers in `icons`, instead of answering that it has none. `check_refs` checks each sprite in
  such a block, also in decisions, and counts them for `duplicate_icons`. Issue #515.
- `validate` keeps the first complete issues that fit the response budget and
  reports `truncated: true` when it omits details.
- `validate` and `lint` limited to some files no longer report cosmetic tags,
  variables, event namespaces or country files as missing when another file has
  them. They also find an event ID that another file uses already. Issue #521.
- `md-mcp build-index` reports a file that vanished before parsing as `file not
  found`, as the server does, instead of `parser worker failed`. Issue #436.
- `parse_string` accepts a leading BOM without shifting source offsets.
- `resolve_sprite`, `check_refs` and the other sprite lookups find sprites written as `SpriteType`,
  `spritetype` or `textSpriteType`, and those that `core.gfx` keeps among its fonts. The key had
  to be spelled exactly `spriteType` before, so 7,203 of Millennium Dawn's 59,277 sprites counted
  as missing. Issue #510.
- `check_encoding(files=...)` checks a file once when the list names it more than
  once, for example as `common/a.txt` and `./common/a.txt`. Issue #434.
- `check_encoding` and `lint` report missing files and fail if none exist.
  `focus_layout` and `check_refs` count only files they parsed and report an
  error if they could not parse any of the requested files.
- `lint` checks the remaining files when one was deleted or renamed. Before, the style check and
  many other validators failed on the missing file and reported nothing. Issue #523.
- `validate` gives each validator the arguments Millennium Dawn's CI gives it, as `lint` does, and
  both can now run `ai_equipment` with its buildability check. `lint` failed on it before, and
  `validate` skipped the extra checks. Issue #522.
- `fix_lint(path=...)` returns `{ok: false, error}` when the file cannot be read,
  instead of failing the call. Issue #435.
- `find_references` and `check_refs` recognize character recruitment, retirement,
  promotion, `is_character`, leader trait effects and trait lists. Idea searches
  find both sides of `swap_ideas`.
- `check_refs` no longer reports names that exist. In an MIO file `relative_position_id` is an MIO
  trait, and so is the name in `complete_mio_trait`. Decision, category and equipment icons are
  found under the prefix HOI4 gives them. Division templates made by an effect, an advisor's
  `idea_token` and country tag aliases are known. Names that script completes while the game runs,
  such as `tribute_idea_[TAG]`, are counted as `dynamic`. On Millennium Dawn, 2,712 of 2,979
  reports are gone. Issue #511.
- `find_references` finds `has_completed_focus = X` for a focus, and ideas named inside
  `add_ideas = { A B }` or `remove_ideas = { A B }` lists. It missed both before.
- `parse_file(top_level_only=True)` lists nodes even above the full AST size
  limit without retaining nested syntax trees. `list_country_content` rejects
  unknown `include` categories.
- `find_references` finds every use of a name. It read a fixed list of folders for each kind and
  now reads all script, so event pictures, events fired by a scripted GUI and focuses in AI plans
  count. It also knows more script forms: missions (`has_active_mission`, `activate_mission`),
  `has_decision`, `relative_position_id`, `ai_national_focuses`, `random_events`,
  `check_variable = { X > 5 }`, temporary variables, arrays, `[?X]` in texts and bare country tags.
  Searches with thousands of hits are up to four times faster, and a rare name takes a quarter of
  a second. Issues #512 and #513.
- The localisation index files a key under the language in the file name, as
  HOI4 does, when the `l_<language>:` header names another language. Lookups in
  the filename language now find it. Rebuilds the localisation cache once. Issue #439.
- `resolve_loc` and `list_country_content` know Korean (`ko`). An unknown language code is an
  error that lists the known ones, not "Loc key not found", and an unknown
  `MD_MCP_DEFAULT_LANG` means English with a warning. It made `check_refs` report every
  localisation key as missing. Values with bare quotes inside are read too. Issue #529.
- Name-based resolvers report shadowed definitions. Additive on-actions keep
  their source list without logging duplicate warnings. `md://` errors name
  the missing ID or explain why the indexed definition could not be read.
- With `HOI4_PATH` set, base game files in folders that the mod replaces with `replace_path` are no
  longer listed, so a reference to an event or idea that only the base game has is reported as
  missing. A localisation key in a `replace` folder wins over the same key outside one, also in a
  submod. Issue #530.
- Parse negated `meta_effect` parameters (`-[PP]`) and apostrophes inside names
  (`FRA_d'estienne_d'orves_class`). `common/decisions/Ukraine.txt` returns to the
  decision index and `common/ai_equipment/FRA_naval.txt` parses without errors.
  A second leading `?` in `-[??x]` is now rejected. Parser-backed caches rebuild once.
- `find_unreferenced(kind="idea")` scans a warm corpus in about a second instead of a
  minute: the reference loop skips files and lines that cannot hold a reference
  and matches whole tokens instead of an alternation of every idea name. Counts
  stay the checkout finder's.
- `find_unreferenced` no longer calls names unused that are in use: scripted localisation after a
  scope, such as `[ROOT.GetName]`, or inside other scripted localisation, and ideas used as
  `token:NAME`. It also lists the names it skipped before, those written on one line or with a
  comment after the brace. Unused ideas that a player can still pick, such as companies and
  military spirits, are listed apart under `allowlisted`. Issue #527.
- `lint(validators=["auto"])` routes the `dynamic_tokens` validator to the paths it
  scans (`.txt` under `common/`, `events/`, `history/`, `.gui` under `interface/`,
  `.yml` under `localisation/english/`).
- `validate` and `lint` limited to a new file report the IDs and sprites it repeats from other
  files. They reported a duplicate only for the file that comes first. Findings are no longer
  lost when the file name has a space or a leading `!`, or when another folder has a file of
  the same name, as with `events/Cuba.txt` and `common/decisions/Cuba.txt`. Issue #543.
- `validate()` reports an error if the checkout has no default validators.
  `validate(staged_only=True, files=[...])` no longer includes unstaged paths.
  In-process validation no longer reuses another checkout's validators or helpers.
- `validate(delta=True)` accepts a baseline folder made by Millennium Dawn's CI. It refused every
  one with "Baseline toolshash mismatch", because it hashed other files than the CI does. Issue
  #524.
- `summarize_game_log`, `focus_overlap_scenarios` and `run_output` run the server's
  own copy of md-mcp in their helper process, so they work when the server runs from a
  source tree that is not installed. Issue #442.
- `tick_audit(tree=True)` gives the full cost of every branch, as `tick_audit.py --tree` does.
  Before, a smaller `node_limit` also gave smaller totals: 176,831 instead of 284,070 on
  Millennium Dawn with the default limit. Issue #525.

## 1.1.0 - 2026-10-28

### Added

- `rename_focus_ids` returns a read-only rename plan and bounded per-file previews, with
  newline preservation and localisation BOM guidance. Sources hidden by a submod are refused.
- `tick_audit` adds paginated hook, event, and decision lists, cadence filters, and bounded
  call trees.
- `render_focus_tree` draws one assembled focus tree the way the VSCode focus preview does
  (96x130 slots, prerequisite lines that turn half a row from the parent toward the child,
  dashed OR groups, red mutually exclusive links) and writes a PNG and/or a self-contained HTML
  page under `<cache_dir>/renders/`, returning the paths and their sizes. Writes are atomic and
  the PNG stays within 8192 px a side and 40 M pixels. Choose the tree with `tree`, `file`, or
  `tag`. `country`, `completed`, and `date` set the scenario, and the mod's own evaluator
  (`tools/analysis/focus_overlap_report.py`, as used by `focus_overlap_scenarios`) decides which
  `offset` blocks apply and which conditional icon shows, with `has_focus_tree` decided against
  the tree being drawn. Undecidable offset triggers are reported as unevaluated; an undecidable
  icon gate is passed over. `country` defaults to the tree's own country. `focus_ids` globs or
  `region` crop the view, `hide_branches` hides a branch and every focus that only it unlocks,
  `highlight` outlines focuses, and `ref` renders a git revision for before/after comparisons. A
  tag or file holding only shared focuses gets the trees that import them. Labels wrap into the
  room beside each focus (three lines at most, cut with `...`) rather than running into their
  neighbours, and PNG labels use a system font with accented letters. PNG output and icons need
  Pillow, the new `render` extra (also in `dev`); uncompressed BGRA `.dds` icons are decoded
  directly, about four times faster than Pillow's own decoder.
- `check_refs(kinds=["duplicate_icons"])` reports focus icon ids reused within a file, with
  focus ids and file:line sites, pagination, and counts-only support. It runs only when named.
- `loc_langs` setting (`MD_MCP_LOC_LANGS`, config.toml `loc_langs`; comma-separated ISO codes or
  `*`). The localisation index now covers only these languages, default `default_lang` plus
  `en` (the fallback is always indexed). Each language set has its own cache (`loc-en`,
  `loc-de_en`), so a process with fewer languages never deletes another's shards.
  `resolve_loc` / `list_keys` for any other language fall back to an on-demand, in-memory scan of
  that language's files, invalidated by file signature. `md-mcp doctor` prints `loc_langs`.
- Sharded index cache: an index with `sharded = True` stores one JSON shard per contributing file
  under `<name>.data/`. A corrupt or missing shard re-parses only that file; removed files' shards
  are deleted. Enabled for localisation.
- Total coverage floor of 85% in CI, next to the changed-line gate. A PR that only removes tests
  changes no `src` line, so the changed-line gate alone could not catch a drop.

### Changed

- `validate` and validator-backed `lint` results include per-validator `elapsed_s` timings.
  Concurrent run-all remains unchanged pending the measurement tracked in #173.
- `focus_overlap_scenarios` answers `has_focus_tree` with the file's own `focus_tree` id when the
  mod's helper can decide it, matching the helper's CLI, so offsets gated on the tree are applied.
  `scenario.focus_tree` reports the tree. Older helpers leave those tests unknown, as before.
- Focus tree assembly moved out of `focus_layout` into `analysis/focus_tree.py`
  (`assemble_tree_instances`, `layout_file`, `resolve_positions`, `available_shared_files`,
  `scope_relpath`, `coordinate`, `SupportsFilesForTag`), shared by `focus_layout` and
  `render_focus_tree`. `focus_layout`'s output is unchanged.
- `analysis/focus_scenario.py` holds the scenario checks (`check_country`, `check_completed`,
  `check_date`) and `ScenarioEvaluator`, which wraps the mod's
  `tools/analysis/focus_overlap_report.py`. `focus_overlap_scenarios` uses the same checks, so it
  now refuses an impossible calendar date before starting the helper, with the same message.
- `paradox/schema.py` gains `focus_icon_choices`, which reads all three focus icon forms, and
  `focus_prerequisites` and `focus_mutually_exclusive`, which focus records and layout records
  now share.
- `generate_gfx_merge` finds blocks with compiled patterns in place of four character loops. The
  merged text and the report are unchanged. On `interface/goals.gfx` (1.2 MB) the call drops from
  339 ms to 216 ms, and the block scan inside it from 165 ms to 47 ms.
- The lexer's string token is spelled as plain runs separated by escapes. It matches the same
  strings: all 756 k string tokens in the mod are unchanged. The old spelling kept about 210 bytes
  of regex state per character while matching, 227 MB for a 1 MB string. Tokenizing the whole mod
  takes the same time.
- `Node` no longer stores `operator_token`, `value_attachment_token`, or `value_start_token`.
  Nothing read them, and each was held for every node. Trees for 8 MB of focus source drop from
  246 MB to 184 MB (44 files on the real mod); `05_usa.txt` alone from 41 MB to 29 MB. Parse
  results are unchanged. `hoiparser.ts` keeps all five tokens; see `docs/parser.md`.
- `tick_audit` and `estimate_gdp` run their child through `run_in_group`, like the validators and
  lint scripts. A timeout now kills the child's whole process group. Payloads are unchanged.
- `validator_mode = subprocess` (the alias for `isolated`) is resolved when settings load.
  `md-mcp serve` no longer warns that the alias is unsafe, and `md-mcp doctor` prints
  `validator_mode: isolated` for it.
- `generate_loc_stub` no longer returns `bytes_to_write`. Over MCP the field arrived as the same
  string as `txt`, so every response carried its content twice. `txt` still starts with the BOM
  character when `bom_prefix=True`.
- The lexer's string token no longer backtracks exponentially on an unterminated string with a
  long run of backslashes. Well-formed strings lex as before. An unterminated `"C:\dir\"` with no
  later quote is now a parse error; `hoiparser.ts` closes it by backtracking. See `docs/parser.md`.
- Localisation escape decoding now distinguishes `\\n` (literal backslash followed by `n`)
  from `\n` (line feed). The localisation cache version is 4 so cached values are rebuilt.
- `validate` run-all results now keep each validator's scoped `unattributed` count and return
  the sum at the top level, including `counts_only` and delta responses. A named run already
  did. These findings stay outside severity totals and the scoped issue list.
- `validate(files=[...])` checks each path against the submod overlay and then the base mod
  before running anything. A path in neither returns `{ok: false, error: "scope file not
  found: …", missing: [...]}`, not an upstream traceback. `lint` scopes are unchanged.
- `line_starts` (and the GFX index's line-offset table) now scans with a `str.find` loop instead of
  a per-character Python loop, and the tokenizer builds its line table lazily on the first parse
  error rather than in `Tokenizer.__init__`. Output is unchanged; `parse_string` on `05_usa.txt` is
  noticeably faster.
- `find_references` is much faster: files that do not contain the target as a literal substring skip
  the regex (every reference pattern embeds the escaped target, so results are identical), and decoded
  file contents are kept in a stat-keyed in-process cache (`analysis/text_cache.py`, default 128 MB
  of decoded text; once full, further files are read but not cached rather than churning the cache,
  override with `MD_MCP_TEXT_CACHE_BYTES`). On the real mod, warm `focus` / `sprite` / `flag` lookups
  drop from about 1.1-1.5 s to 50-90 ms; the directory walk still runs per call so added, edited, and
  removed files are always seen.
- Parsed ASTs are now cached across tool and resource calls (`paradox/ast_cache.py`): a
  process-wide LRU keyed by `(path, mtime_ns, size)`, bounded to 32 files
  (`MD_MCP_AST_CACHE_SIZE`) and 8 MB of source text (`MD_MCP_AST_CACHE_BYTES`; ASTs are
  ~23x their source). `resolve_focus`, `focus_graph`, the scope walkers behind
  `focus_layout` / `check_refs` / deep `find_focuses` filters, and the `md://` resources share it,
  so a repeat call on `05_usa.txt` drops from ~700 ms to ~30 ms. Parse errors are not cached.
- `GenericTxtIndex._rebuild` is incremental after the first load: the refresh diffs disk against
  the signatures this process loaded (not the shared manifest, which another server or
  `build-index` may have rewritten), and only keys in changed files are
  recomputed (winner/duplicate state matches a full rebuild, including un-shadowing on removal)
  instead of rebuilding every map and rewriting the whole payload. English loc, 232 k keys:
  one-file edit 1.0-1.9 s -> 25-60 ms, startup ~1.0 s -> ~0.65 s.
- Localisation cache version 2 -> 3 (language-scoped, sharded). Old `v2/` caches are ignored.
  `LocalisationIndex.list_files()` now covers indexed languages only; `list_country_content`
  still lists a country's loc files in every language (it walks `localisation/` directly).

### Fixed

- Index ideas containing only `allowed_civil_war`, `on_add`, or `on_remove`, and rebuild older
  idea caches.
- Match the AST cache benchmark callback to the parser signature without changing behavior.
- Correct the documented newline escape behavior of the GFX merge scanner.
- Vanilla files the engine loads but the strict parser rejected (leading-`+` numbers,
  acute-initial symbols, bare `{ ... }` list entries, unterminated final block) now parse:
  the first three token/AST-wide, EOF recovery for vanilla-only files (mod files stay
  strict). Vanilla idea/event/decision/gfx/definition files that the game reads index
  fully (e.g. `common/ideas/SOV.txt`, `interface/powerbalanceview.gfx`); `parse_file` on a
  vanilla path recovers too. Index caches for the affected kinds were version-bumped.
- Focus records read every `mutually_exclusive` block of a focus. `resolve_focus`,
  `find_focuses(mutex_with=...)` and `focus_graph` saw only the first block.
- Every in-process import of the mod's `tools/` scripts now shares one lock. A tool's first
  import of `shared_utils` could fail with `KeyError` when another tool reset the same module at
  that moment (for example `fix_lint` while `validate` maintained its cache).
- A hex value such as `color = 0xffffffff` parses as one integer. It read as `0` with a stray
  `xffffffff` entry after it, because the hex branch of the number token came last and accepted
  decimal digits only. Ported from `hoiparser.ts`. On the real mod this changes 66 values in
  `interface/core.gfx` and nothing else; no index stores them.
- `generate_gfx_merge` starts a new line before it appends to a document with no closed
  `spriteTypes` root. When the last line was a comment with no newline, the new block's opening
  line landed inside that comment.

## 1.0.0 - 2026-09-02

First tagged release. Cumulative changes from the initial commit through PR #120. Read-only MCP
server for Millennium Dawn HOI4 mod development: 28 tools and 6 `md://` resources that resolve
identifiers, audit cross-references, parse and lint content, and scaffold new blocks for the agent
to write.

### Added

- 28 read-only tools and 6 resources (`md://focus/{id}`, `md://loc/{key}`, `md://sprite/{name}`,
  `md://event/{event_id}`, `md://decision/{decision_id}`, `md://idea/{idea_id}`).
- Paradox parser ported from `MD-VSCode-Utility-Tool/src/hoiformat/hoiparser.ts` (lexer,
  recursive-descent parser, AST dataclasses,
  schema projections for focus/event/decision/idea/sprite).
- Generators that return content as strings: `generate_focus`, `generate_event`,
  `generate_decision`, `generate_idea`, `generate_gfx_entry`, `generate_gfx_merge`,
  `generate_loc_stub`.
- Indexes and caches for focus, event, decision, idea, localisation, and GFX, with a per-index
  `(mtime_ns, size)` manifest and an atomic JSON write path.
- Vanilla fallback for sprites: `resolve_sprite` and `check_refs` answer vanilla-only sprites from
  the mod's committed `tools/validation/vanilla_sprites.txt` manifest when `HOI4_PATH` is unset.
- CLI subcommands via `md-mcp`: `serve`, `build-index`, `doctor`. `Settings` reads CLI flags, env
  (`MD_MOD_ROOT`, `HOI4_PATH`, `MD_MCP_CACHE_DIR`, `MD_MCP_VALIDATOR_MODE`, `MD_MCP_DEFAULT_LANG`,
  `MD_MCP_SERIAL_PARSE`), and `~/.config/md-mcp/config.toml`.
- Validator wrapping: `ValidatorRunner` runs each `validate_*.py` in an isolated child process by
  default to avoid forking the MCP stdio loop. `IssueAttributor` resolves non-uniform `Issue.file`
  (empty, basename, mod-relative, `"unknown"`) against the real file list.
- Validator auto-routing: `VALIDATOR_AUTO_MAP` selects validators from a file scope; nightly drift
  snapshots guard against upstream routing changes.
- Analysis tools: `find_focuses`, `find_references`, `list_country_content`, `focus_graph` (summary,
  ids, full, paths tiers), `check_refs`, `focus_layout`, `diff_summary`, `check_encoding`.
- `check_equipment_variant`: audits a `create_equipment_variant` block against current hull slots
  and module categories, paginated by `limit`/`offset`.
- Output-budget system: `enforce_budget` measures UTF-8 byte length of `json.dumps` output (not
  character count) and trims heavy keys until the ceiling is met; `paginate`, `clip_strings` (UTF-8
  byte aware), and per-tool `total`/`returned`/`truncated` fields.
- Lint: `mode=changed|staged|all`, `checks=...` subsets scripts, `validators=...` runs
  domain-matched mod validators on the scope (`auto`, `*`, or explicit names), with `unattributed`
  issues surfaced instead of dropped.
- GenericTxtIndex shared across focus, event, decision, idea, localisation, and GFX indexes,
  including multi-directory scanning and tuple-key record support.
- Focus index reports partial search status with skipped-file/skipped-record diagnostics.
- Resource handlers anchor matches to the indexed AST node (decision, idea, event, sprite) so a
  nested block sharing the requested ID cannot be returned.
- Path containment consolidated into `util.pathing.contained` and `validate_user_path`; every
  user-supplied source read goes through a containment check.
- GitHub Actions: per-PR Ruff/mypy/test matrix and a nightly integration run against
  `Millennium-Dawn` main that files a deduped issue on failure. Workflows pin GitHub Actions
  by SHA.
- Changed-line coverage gate via `diff-cover` in CI.
- Pre-commit: hygiene hooks plus Ruff check/format. Fixtures excluded (Paradox-format files).

### Changed

- `validate` strict mode applied to single-validator runs and folded through per-validator
  breakdowns in the run-all path, so top-level and per-validator counts reconcile.
- `lint` deduplicates the script-runner code paths; four dead lint wrappers (`lint_braces_tool`,
  `lint_basic_style_tool`, `lint_basic_style_2_tool`, `lint_coding_standards_tool`) removed after
  the upstream validators they shelled out to were consolidated.
- `diff_summary` hardened against option-like `base` values, rename ID mismatches, and uses
  real-repo regression tests.
- `focus_layout` clamps negative `limit` to 0 at entry and routes `include_positions` through
  `paginate()` for consistent edge-case semantics.
- Index rebuild uses deterministic file iteration; duplicate-ID shadowing during rebuild now logs
  a warning naming the duplicate key and files.
- `EVENT_KINDS` and `SPRITE_KINDS` are canonical tuples in `paradox/schema.py`; `SEVERITY_RANK`
  lives in `validators/__init__.py`.
- Lexer line/column calculations routed through `util/line_numbers`; offset-to-line conversion
  clamps negative positions.
- `validate_mios` auto-routing widened to cover upstream's expanded scan domain (MIO tree,
  company traits, equipment stats, MIO policies).
- Mod-encoding lint check skips cleanly when no `.mod` files exist, matching the empty-scope skip
  shape used by scoped modes.
- Collection type annotations modernised (`list[...]`, `dict[...]`, `tuple[...]`) across the
  package.
- MCP registration docs updated for Claude Code project-scope setup.
- `py.typed` marker added; `tomli` import narrowed to Python <3.11.

### Fixed

- `parse_file` reads restricted to `mod_root` and `vanilla_path` with containment, regular-file,
  and `.txt`/`.gfx` extension checks.
- GFX scanner restricted to sprite containers so nested impostor blocks never enter the index.
- `enforce_budget` now measures UTF-8 bytes (not JSON character length); unserializable payloads
  return a bounded error response instead of being swallowed.
- `check_refs` now audits tags whose focus files live in the vanilla install (previously reported
  "not found").
- `focus_graph` paths tier flags `estimate_unreliable` on nodes inside a prerequisite cycle and
  counts unparsable string costs.
- Fileless validator issues (some events/decisions validators) surfaced as `unattributed` instead
  of dropped under scoped lint runs.
- `_looks_like_slot_wrapper` no longer misclassifies empty or unknown-property ideas.
- Resource handlers anchor to the indexed AST node (decision, idea, event, sprite), rejecting
  ambiguous matches.
- Malformed focus blocks raise in `resources.py` instead of returning an empty body.
- Index cache rebuilds on a wrong-shape manifest instead of raising `TypeError`/`ValueError` out
  of `load_manifest`.
- `find_references` event regex built from `EVENT_KINDS`; boundary and nonempty cases covered.
- Equipment variant fixture refreshed against current upstream modules and hull slots.
- Pathing tests isolated from `MD_MOD_ROOT` so the default unit suite is hermetic.

### Development

- Ruff 0.8.6 pinned in `dev` extras with `line-length = 100`, `target-version = "py310"`, and the
  `B/E/F/I/RUF/SIM/UP006/W` selection.
- Mypy checks `src` and `tests` with `warn_redundant_casts` and `warn_unused_ignores` enabled;
  `pytest`, `yaml`, and `mcp` typed-stubs ignored.
- Pre-commit hooks include Ruff check/format; mypy runs in CI only.
- `uv.lock` tracked for reproducible installs.
- Python support: `>=3.10`.
- Nightly integration workflow runs against `Millennium-Dawn` main with a drift snapshot that
  fails on routing changes; validator routing refresh lands via snapshot regen.
- Validator routing and lint snapshot tests catch upstream drift before merge.
