# Paradox Script Parser

Direct port of `MD-VSCode-Utility-Tool/src/hoiformat/hoiparser.ts`. Recursive-descent
over a token stream. Produces a tagged-union AST suitable for JSON
serialisation back to the agent.

## Why port instead of using a library?

No existing Python paradox parser handles HOI4's specific quirks:

- `>=`, `<=`, `!=`, `>`, `<` as operators (not just `=`).
- `unitnumber` suffixes: `5%`, `42%%` (single = stock-percent, double = stockpile-percent).
- Value attachments: `value @attachment_name`.
- `[VAR]` placeholder identifiers in template files.
- BOM-aware reading.
- Symbol regex that includes the full Unicode range `[ -ɏ]` to support
  non-ASCII identifiers in localisation contexts.

All three workspace tools have hand-rolled parsers; the VSCode one is the
most complete, so it's the source of truth.

## AST shape

`Node` is the universal type. A file parses to a "root" Node whose `value` is
the list of top-level child Nodes.

```python
@dataclass(slots=True)
class Node:
    name: Optional[str]  # e.g. "focus" in `focus = { ... }`
    operator: Optional[str]  # usually "=", sometimes ">=", "<=", "!=", "<", ">"
    value: NodeValue  # tagged union (see below)
    value_attachment: Optional[SymbolNode]  # for `value @attach` syntax

    name_token: Optional[Token]
    value_end_token: Optional[Token]
```

`hoiparser.ts` also keeps the operator, value-start, and value-attachment tokens.
Nothing here reads them, and each one is held for every node, so the port leaves
them out. That cut the trees for 8 MB of focus source from 246 MB to 184 MB. `slots=True` on
the node classes later brought it to about 145 MB. `Token` and `SymbolNode` remain
frozen and can be used as dictionary keys.

`NodeValue` is the tagged union of:

```python
NodeValue = Union[
    None,  # keyword-only nodes, e.g. `add_namespace`
    str,  # quoted string literal (escapes resolved)
    int | float,  # numeric
    SymbolNode,  # bare identifier (e.g. `yes`, `TAG`, `idea_name`)
    list[Node],  # block contents `{ ... }`
]
```

`SymbolNode` wraps unquoted identifiers so the union stays trivially type-discriminable.

## Token taxonomy

From `lexer.py`:

<!-- markdownlint-disable MD060 -->
| Token type | Pattern (Python-flavoured regex) | Examples |
|---|---|---|
| `comment` | `#.*(?:[\r\n]|$)` | `# this is a comment` |
| `operator` | `>=`, `<=`, `!=` first, then `[={}<>;,]` | `=`, `{`, `}`, `>=` |
| `string` | `"[^"\\]*(?:\\[\s\S][^"\\]*)*"` | `"localised key"` |
| `symbol` | `-\[\??[\w:\._@\-\^\/\u00A0-\u024F\|][\w:\._@\-\?\^\/\u00A0-\u024F\|]*\]` or `(?:(?!0x[0-9a-fA-F])\d+|(?:\d+\.)?)[a-zA-Z_@\[\]\u00B4][\w:\._@\[\]\-\?\^\/\u00A0-\u024F\|']*` | `ISR_idf`, `[VAR]`, `5.cycle_var`, `10_percent_x`, `´45`, `-[?var]`, `-[PP]`, `FRA_d'estienne` |
| `date` | `\d+(?:\.\d+){2,}` | `1936.1.1`, `2030.1.1.12` |
| `unitnumber` | `(?:[+-]?\d*\.\d+|[+-]?\d+)(?:%%?)` | `5%`, `42%%`, `-3%`, `+2%` |
| `number` | `0x[0-9a-fA-F]+|[+-]?\d*\.\d+|[+-]?\d+\.?` | `42`, `-3.5`, `+0.10`, `1.`, `2030.1`, `0xffffffff` |
| `eof` | `$` | (end of stream) |
<!-- markdownlint-enable MD060 -->

The order in `_TOKEN_TYPES` matters: multi-character operators and dates must precede
competing single-character/number patterns. `symbol` remains before `date` and `number`
so `539.productivity_state_var` is one symbol. Dates are retained as `SymbolNode`s, not
converted to floats. The integer number branch accepts a trailing dot (`0.`); the
fraction branch precedes it so `2030.1` remains a decimal. The hex branch precedes
both, so `color = 0xffffffff` is one integer and not `0` with a stray `xffffffff`.
Decimal numbers and unitnumbers accept a leading `+` (a deliberate divergence from
`hoiparser.ts`, below); hex stays unsigned and the date branch stays unsigned, so
`1936.1.1` and `0xff` keep their precedence over a signed decimal.

The string pattern differs from `hoiparser.ts`, whose `[^"]` fallback also
accepts backslashes and backtracks exponentially on an unterminated string with
a long run of them. Here a backslash always takes the next character with it.
An odd run of backslashes before a quote escapes that quote, and an even run
leaves it as the terminator. Well-formed strings match as before. The one change
is `"C:\dir\"` with no later quote: the TS pattern backtracks and closes the
string there, and this one reports it as unterminated. The `generate_gfx_merge`
scanner reads quotes the same way: its escape consumer also pairs a backslash with
exactly the next character, including a newline.

The pattern is written as plain runs separated by escapes, not as one
alternation repeated per character. Both spellings match the same strings. The
repeated alternation made the regex engine keep about 210 bytes of state for
every character of a string while matching it, 227 MB for a 1 MB string. The
longest string in the mod is under 4 KB, so this is a guard against a malformed
file, not a speedup: tokenizing the whole mod takes the same time either way.

`Token.start` and `Token.end` are Python `str` indices into the source
(code points, not UTF-8 bytes; they coincide for ASCII), not line/column.
To translate to line numbers, use `line_starts(text)` +
`pos_to_line(pos, line_starts)` from `src/md_mcp/util/line_numbers.py`.
We learned this the hard way — early code
treated `Token.start` as a line number and produced subtly wrong line
references in `parse_file`'s `top_level_only` mode.

## Recursive descent

```
parseFile  := parseBlockContent(EOF)
parseBlockContent(terminator) := (parseNode)* terminator
parseNode   := SYMBOL (operator parseValue)?
              | NUMBER | STRING | SYMBOL                  (bare value at top level)
parseValue  := { parseBlockContent('}') }
              | SYMBOL | STRING | NUMBER | UNITNUMBER
              [ '@' SYMBOL ]?                              (value attachment)
```

With `parse_string(..., close_blocks_at_eof=True)` — mirroring the upstream TS
`ParseOptions.closeBlocksAtEof` (default false there and here) — a block still open at
EOF closes there instead of failing the parse; its `value_end_token` is the eof token,
so source-extent slicing still reaches the end of the text. The index layer enables
this flag **only for files under the vanilla root** (see `util.pathing.is_under_vanilla`
and `indexes.base.parse_files`): the game loads vanilla files this way, while mod files
keep the strict parse errors the agent sees (and which `track_parse_errors` indexes)
instead of silently recovering a broken mod block.

The parser keeps two tokens in the resulting `Node` (`name_token` and
`value_end_token`) so downstream consumers can slice the original source by
offset. `resources.py` uses them to preserve comments and whitespace when
returning raw blocks via `md://`.

## Deliberate divergences from `hoiparser.ts`

The port is otherwise token-for-token; these divergences cover content in vanilla
or the mod that the upstream TS parser rejects
(all diagnosed against `MD-VSCode-Utility-Tool/src/hoiformat/hoiparser.ts`, which
offers only the `closeBlocksAtEof` option of these):

1. **Leading `+` decimal numbers / unitnumbers.** Vanilla files such as
   `common/decisions/ETH.txt` write `consumer_goods_factor = +0.10`. The engine reads
   them; TS's `-?`-only number rejects them and kills the whole file. Hex stays
   unsigned and dates stay unsigned, so hex (`0xff`), date (`1936.1.1`) and percent
   (`+5%`) precedence is unchanged.
2. **Symbols may start with U+00B4 ACUTE.** Vanilla `events/WUW_Germany.txt` writes
   `base = ´45`. The character already sits inside the symbol continuation range
   `\u00A0-\u024F` that both parsers accept after the first character; only this one
   character was added to the start class. No general widening of non-ASCII symbol
   starts — other Unicode punctuation continues to fail lexing as before.
3. **Anonymous `{ ... }` block entries.** Vanilla `events/TAOG_Siam.txt` has a bare
   `{ icon = ... model = ... }` list element inside a named block. TS rejects it; the
   engine tolerates it. The parser now builds a faithful anonymous Node (`name` and
   `operator` stay None, `value` is the block's children, `value_end_token` is the
   closing brace), so raw-text slicing behaves like a named block's. Extractors
   (`schema.py`) and `Node.get` skip nameless nodes, and the error position for
   *malformed* `{{{`-style garbage moves one brace deeper (`Expect a '}'` at the eof
   position instead of `Expect name...` at the second brace) — the diagnostic stays
   precise, which is what the position tests pin.
4. **`close_blocks_at_eof` recovery option.** Mirrors the TS `ParseOptions` flag
   (added upstream with the same default-false semantics). Used only for vanilla-root
   files during indexing/resolution; mod files keep strict diagnostics.

5. **Negated bracketed values.** Script values such as `-[?ukr_btr60_amount]`
   and the `meta_effect` parameter form `-[PP]` (`common/decisions/Ukraine.txt`)
   are one symbol, preserving the full expression and its source span. This narrowly
   admits the bracketed form without changing negative number tokenization.

6. **Digit-leading symbols.** Mod triggers such as `10_percent_government_popularity`
   are one symbol when digits are immediately followed by a symbol-start character.
   A hexadecimal prefix keeps its existing numeric precedence, and dates, decimal
   numbers, and percentages retain their existing tokenization.

7. **Apostrophes inside symbols.** `common/ai_equipment/FRA_naval.txt` names a
   design `FRA_d'estienne_d'orves_class`. A `'` is accepted after a symbol's first
   character, never as its first character.

These changes widen acceptance; nothing about malformed input outside these seven
shapes fails later or more quietly than before. Index persist caches were version-
bumped (idea/gfx/focus/event/decision/definitions-based to force a rebuild) exactly
because previously-failing files now parse and must not be served stale errors.

## BOM handling

`parse_string` and `iter_top_level_nodes` skip one leading `U+FEFF` without
changing the source string. Token offsets and diagnostic columns still count
that character. A `U+FEFF` inside a quoted string stays in the value.

`util.encoding.read_text` removes a leading UTF-8 BOM before decoding a file,
so offsets for file reads refer to the decoded text. On disk, `.txt` scripts
must not have a BOM and `.yml` localisation files must have one.

## Common shape extractors

`paradox/schema.py` provides typed projections from a parsed AST:

- `extract_focus_records(root, source=None)` →
  `[{id, line, kind, x, y, cost, icon, prerequisites, mutually_exclusive,
  relative_position_id, ai_will_do}]`
- `extract_event_records(root, source=None)` →
  `[{id, line, kind, namespace, file_namespaces}]`
- `extract_decision_records(root, source=None)` → `[{id, line, category, parsed}]`
- `extract_idea_records(root, source=None)` → `[{id, line, category, slot}]`
- `extract_sprite_records(root, source=None)` → `[{name, kind, texturefile, line, parent}]`

Pass the text used to parse `root` as `source` for 1-based line numbers.
Without it, `line` is `None`. A decision's `parsed` field summarizes cost,
timing, gates and whether `ai_will_do` is present. With `source`, it also
includes short excerpts of script blocks. A sprite's `parent` names its
containing block, such as `spriteTypes`.

These centralise the AST walks so resolvers / analysis / generators share
one source of truth on field semantics. Add new shapes here rather than
re-walking in each consumer.

`is_focus_file_content(text)` and similar cheap-substring prefilters let the
index layer skip files that obviously don't contain the kind of record it's
looking for, before paying the parse cost.

## Differential testing

[`tests/test_parser_differential.py`](../tests/test_parser_differential.py)
compares `parse_string` with the extension's compiled `parseHoi4File` on shared
syntax, strict errors and EOF recovery. It checks the full tree, including
symbols, attachments and both retained tokens. The Node helper converts UTF-16
offsets to Python character indices and omits the tokens the port does not store.
Python-only syntax stays in `tests/test_parser.py`.

See [Parser comparison](./development.md#parser-comparison) for the build and
pytest commands. Check `MD-VSCode-Utility-Tool/src/hoiformat/hoiparser.ts`
before changing the port to match a new result.

## Common pitfalls

### `Node.children` is a method

```python
# Wrong — crashes with "'method' object is not iterable"
for c in node.children:
    ...

# Correct
for c in node.children():
    ...
```

This diverges from the TS implementation where `children` is computed lazily.
The Python AST exposes it as a method to avoid hidden allocation.

### `Token.start` is a source offset

```python
from md_mcp.util.line_numbers import line_starts, pos_to_line

# Wrong — produces nonsense line numbers
return {"name": child.name, "line": child.name_token.start}

# Correct
starts = line_starts(text)
return {"name": child.name, "line": pos_to_line(child.name_token.start, starts)}
```

### Empty blocks parse to `value=[]`

A `focus = { }` Node has `value=[]`, not `value=None`. Don't treat them as
distinct — use `isinstance(value, list)`.

### `SymbolNode` vs `str`

`yes`, `no`, `TAG`, bare identifiers are `SymbolNode(name="yes")`, not `"yes"`.
Quoted strings (`"yes"`) are plain `str`. Be deliberate about which one you
match against; `extract_*_records` normalises to bare strings where it makes
sense.

```python
v = node.value
if isinstance(v, SymbolNode) and v.name == target:
    ...
elif isinstance(v, str) and v == target:
    ...
```

## Performance

The parser is single-pass linear in source length. On the real mod:

- ~5,000 focus records across ~80 files: ~3 s cold (parallel), ~10 s serial.
- A single 50 KB file: ~5 ms.
- A single 2 MB vanilla event file: ~80 ms.

The parser **doesn't** do whitespace-trivia tracking, full AST validation,
or scope resolution — those are the validators' job.

## What's NOT in the parser

- **Scope semantics.** `ROOT`, `THIS`, `PREV`, `FROM`, country/state scope chains.
  Validators in `Millennium-Dawn/tools/validation/` handle scope checking.
- **Modifier name validation.** Modifier names are just symbols to the parser.
- **Asset existence.** `texturefile = "..."` is parsed; whether the file exists
  is a gfx index / validator concern.
- **Localisation key validation.** A loc reference like `[Country.GetName]` is
  parsed as a symbol; whether the key resolves is the loc index's job.

This separation is deliberate: the parser stays small and stable, and the
higher-level concerns layer on top.
