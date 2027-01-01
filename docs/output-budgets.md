# Output Budgets

How the server keeps tool responses small enough to survive the MCP client's
per-call output cap. This is the most important invariant in the codebase.

## The constraint

MCP clients (Claude Code, Cursor, Continue) enforce a per-call output cap of
roughly **25K tokens ≈ 100 KB** of serialised JSON. Exceed it and the call
fails — and the failure mode is *worse* than a normal exception, because the
client's recovery loop interprets oversized output as a tool malfunction.

Mod content is large. USA has 700+ focuses; a hot loc key like
`TT_IF_THEY_ACCEPT` has thousands of references. The naive "dump everything"
response shape blows the cap in seconds.

## The case study: `focus_graph(tag="ISR")`

Before optimisation, `focus_graph("ISR")` returned:

- **407,061 bytes** of JSON
- **17,492 lines**
- 667 nodes + 1,081 edges, each with full metadata

With Millennium Dawn at `ae96f855128`, ISR has 667 nodes and 1,106 edges.
With default limits, the SDK budget estimate for each tier is:

| `detail` | Bytes | Notes |
|---|---|---|
| `summary` *(default)* | **2,618** | Counts, roots, cycles, dangling, 20 sample IDs |
| `ids` | 99,877 | 100 nodes (`id`, `line`, `kind`, `file`) and 349 edges |
| `full` | 99,918 | Full per-node metadata, capped at `node_limit=100`; edges trimmed to fit (44) |

When the `ids` or `full` page is over budget, edges are trimmed first, then nodes, and
`edges_returned`/`nodes_returned` report what was kept.

Start with `summary`, then request `ids` or `full`. Use `focus_ids=[...]` to
pin a subset, or `include_nodes=False` to leave more room for edges.

## The pattern (apply to every list-returning tool)

```
┌─────────────────────────────────────────────────────────┐
│ 1. Default to small output                              │
│    Return counts + sample. No full lists unless asked.  │
├─────────────────────────────────────────────────────────┤
│ 2. Accept opt-in detail                                 │
│    detail="summary"|"ids"|"full",                       │
│    include=[...], limit=N, offset=M,                    │
│    focus_ids=[...] for subset pinning                   │
├─────────────────────────────────────────────────────────┤
│ 3. Always report total + truncated                      │
│    So the caller knows what they're missing.            │
├─────────────────────────────────────────────────────────┤
│ 4. Wrap in enforce_budget(result, heavy_keys=(...))     │
│    Last-line defence. Cuts the listed keys, first key   │
│    first, if the result exceeds BUDGET_BYTES.           │
└─────────────────────────────────────────────────────────┘
```

The pattern lives in [`src/md_mcp/util/response.py`](../src/md_mcp/util/response.py). Its budget measurement uses the SDK's `CallToolResult` serialization, rather than a compact encoding of the dict. It conservatively counts text and structured content together (which is required when structured output is enabled), even though bare-dict tools may currently emit text only. It does not count the enclosing JSON-RPC response envelope.

## Helpers

### `BUDGET_BYTES`

```python
BUDGET_BYTES = 100_000
```

Self-imposed byte ceiling conservatively measured using the SDK's serialized
`CallToolResult` with both compact JSON text content and structured content.
Tools currently returning bare dictionaries may emit content-only results; the
conservative structured-result estimate still fits the same ceiling. The
enclosing JSON-RPC response (including its request ID) is explicitly outside
this budget. Text content uses the SDK's `pydantic_core.to_json(payload,
fallback=str)` conversion (mcp 2.4+), and the enclosing result uses
`model_dump_json(by_alias=True, exclude_unset=True)`.

### `paginate(items, offset=0, limit=200) -> (slice, truncated, total)`

Slice `items[offset : offset + limit]`. Clamps negatives. Returns the slice,
a `truncated` flag, and the original total.

```python
sliced, truncated, total = paginate(matches, offset=0, limit=100)
return {"total": total, "returned": len(sliced), "truncated": truncated, "matches": sliced}
```

### `enforce_budget(result, *, budget=BUDGET_BYTES, heavy_keys=(), page_keys=())`

If the SDK-serialized MCP result exceeds `budget`, shorten the keys in `heavy_keys`,
first key first, until it fits:

- A list keeps its first rows. Lists next to each other in `heavy_keys` are cut to
  one common length, the longest that fits, as if the call had used that `limit`. A
  shorter list among them stays whole. So the next page starts at the same offset for
  every list.
- A dict that the result counts in `<key>_returned` is a page too, and keeps its
  first entries.
- A string or any other dict is dropped whole. So is the first list when not even one
  row of each list fits.

`<key>_dropped` counts what was left out and the result is tagged `size_truncated=True`.
`<key>_returned` and `<key>_truncated` are corrected if the result has them, and so is
`limit`: report it, with `offset`, when several lists share a page, so that the caller
can go on at `offset + limit`. Empty lists and dicts keep their counters.

Pass `page_keys` for the lists counted by `returned`. Cutting one sets `truncated=True`
and updates `returned` (and its alias `count`, if present). If `heavy_keys` is empty,
`page_keys` also gives the order.

```python
return enforce_budget(
    {"ok": True, "nodes": all_nodes, "edges": all_edges, "cycles": cycles, ...},
    heavy_keys=("edges", "nodes", "dangling_prereqs", "cycles", "roots"),
)
```

Use `fit_prefix(result, length, build)` before `enforce_budget` for a page that a cut of
the top-level lists cannot shorten: text, nested lists (`ai_path_report`), or one list
that should give way before the others. For `focus_graph`, reserve space for the
summary, fit the nodes, then use the remaining space for edges.

## Detail tiers

The cleanest API for variable-size output is a **tier knob** rather than
per-field include flags:

```python
def my_tool(target, *, detail: str = "summary") -> dict:
    if detail == "summary":
        return small_response()
    if detail == "ids":
        return medium_response()
    if detail == "full":
        return everything_with_caps()
```

Tiers used in this codebase:

- **`summary`** — counts, top-level shape, a few sample IDs. <5 KB.
- **`ids`** — adds id/line/file/kind per item.
- **`full`** — every parsed field. Always paginated.

For `list_country_content` the equivalent is `include`: counts by default,
specific categories on demand (`include=["focuses", "events"]`), or all
(`include=["*"]`).

## Pagination

`limit` + `offset` are conventional for list outputs. Always return:

```json
{
  "total": 5101,
  "returned": 100,
  "truncated": true,
  "matches": [...]
}
```

Past N=`limit + offset` the response is incomplete; the caller knows to
re-call with a higher offset or use `files_only`/`detail` to shrink.

## Scan budgets

Distinct from output budgets — these bound the *cost* of producing a result,
not its size. `find_references` has a `scan_cap` that bails out of the
filesystem walk after N matches; the caller sees `scan_truncated=True`. Hot
loc keys can have 10K+ matches, and you don't want to walk all of them just
to truncate at the end.

```python
scan_cap = max(limit + offset, 100) * 50 if not files_only else 100_000
```

50× the requested window is enough headroom for pagination but bounds total
work. `files_only` raises the cap because the per-match cost is `dict[k] +=
1`, much cheaper than building a snippet.

## When to break the rules

`validate` is the one tool that can legitimately return a lot of data — the
issue stream is the entire point. The pattern there:

- Default `severity_min="info"` and `limit=500` — both can be raised.
- `counts_only=True` skips the issue array entirely.
- `strict=True` flips warnings → errors for reporting.

If you need to return a lot of data, **make the caller ask for it.** Don't
default to dumping.

## Checking your work

Two complementary tests:

1. **Unit test** with a synthetic large payload + `enforce_budget`:
   ```python
   out = enforce_budget({"items": ["x" * 50] * 500}, budget=1000, heavy_keys=("items",))
   assert out["size_truncated"] is True
   assert 0 < len(out["items"]) < 500
   ```
2. **Live MCP probe** against a real mod. Spin up a stdio client, call the
   tool with a known-big input (e.g. `focus_graph("USA")`), and assert the
   JSON byte length is under your target. See the ISR probe in git history.

## Anti-patterns

- ❌ Returning the entire index dump because "let the agent filter."
  *Why it's bad: blows the budget before the agent ever sees it.*
- ❌ Returning detail "in case the caller needs it."
  *Why it's bad: detail is cheap to fetch on a second call; cap-breaking is irreversible.*
- ❌ Skipping `enforce_budget` because "the data is small in practice."
  *Why it's bad: data isn't small in practice for every mod / branch / language.
   It's free safety; always add it.*
- ❌ Hard-coding a different budget per tool.
  *Why it's bad: `BUDGET_BYTES` is the contract with the client. Tools that exceed
   it are server-side bugs.*
