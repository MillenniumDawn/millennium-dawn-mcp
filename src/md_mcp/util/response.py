"""Response-shaping helpers — pagination + last-line-defense budget guard.

Every list-bearing MCP tool returns JSON over stdio, and the client (e.g. Claude
Code) enforces a per-call output token cap. A single oversized response not only
fails the call, it pollutes the agent's recovery loop. So tools should:

  1. Default to small, summarised output.
  2. Accept `limit` / `offset` (`paginate`) and report `total` + `truncated`.
  3. Wrap their final result in `enforce_budget(result, heavy_keys=...)` as a
     belt-and-braces guard if the caller passes oversized limits.

`BUDGET_BYTES` conservatively measures the SDK-serialized `CallToolResult`,
including JSON text content and structured content when present. The enclosing
JSON-RPC response envelope (including its request ID) is outside this budget.
"""

from __future__ import annotations

from typing import Any, Callable, Sequence

from mcp.types import CallToolResult, TextContent
from pydantic_core import to_json

BUDGET_BYTES = 100_000

# Cap for a text payload (report, fixed file); leaves room for status fields and warnings.
MAX_TEXT_BYTES = BUDGET_BYTES // 2 - 12_000


def coerce_int(value: Any, *, name: str, default: int) -> int:
    """Coerce a pagination bound (`limit`/`offset`) to `int`.

    `None` falls back to `default` (matches the argument being omitted); a
    plain `int` (not `bool`) passes through with a single isinstance check;
    numeric `str`/`float` coerce via `int(float(value))`. Anything else
    raises `ValueError` naming `name` and the offending value.
    """
    if value is None:
        return default
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{name} must be an integer, got {value!r}") from exc


def paginate(
    items: Sequence[Any],
    offset: int | float | str | None = 0,
    limit: int | float | str | None = 200,
) -> tuple[list[Any], bool, int]:
    """Slice `items[offset : offset+limit]`. Returns (slice, truncated, total).

    `offset`/`limit` accept `int`, numeric `str`/`float`, or `None` (falls
    back to the default shown in the signature); anything else raises
    `ValueError`.
    """
    offset = coerce_int(offset, name="offset", default=0)
    limit = coerce_int(limit, name="limit", default=200)
    total = len(items)
    if offset < 0:
        offset = 0
    if limit < 0:
        limit = 0
    sliced = list(items[offset : offset + limit])
    truncated = (offset + limit) < total
    return sliced, truncated, total


def summarize_index_errors(errors: Sequence[dict], sample: int = 5) -> dict:
    """Bounded view of an index's per-file errors: `{total, sample, truncated}`."""
    return {
        "total": len(errors),
        "sample": list(errors[:sample]),
        "truncated": len(errors) > sample,
    }


def enforce_budget(
    result: dict,
    *,
    budget: int = BUDGET_BYTES,
    heavy_keys: Sequence[str] = (),
    page_keys: Sequence[str] = (),
) -> dict:
    """If the emitted MCP result exceeds `budget` bytes, drop heavy keys.

    Drop in `heavy_keys` order (default: `page_keys`), keeping empty lists and dicts.
    Each drop sets `<key>_dropped` and `size_truncated`, and resets that key's
    `<key>_returned` and `<key>_truncated` counters when present.

    `page_keys` names the lists counted by `returned` and its optional alias `count`.
    Dropping one sets `truncated` and recounts the remaining lists before measuring again.

    The caller's input dict is never mutated: when over budget, drops are applied
    to a shallow copy that is returned.

    Guarantees: the returned dict always JSON-encodes to `<= budget` UTF-8
    bytes and is always JSON-serializable, even if `result` itself isn't or
    if dropping every heavy key still leaves it over budget.
    """
    try:
        if mcp_result_size(result) <= budget:
            return result
    except (TypeError, ValueError) as exc:
        return _unserializable_result(exc, budget)

    # Over budget: work on a shallow copy so the caller's original dict is left
    # unchanged. Drops only touch top-level keys, so a shallow copy is enough.
    # The happy path above returned before this point, so the copy only happens
    # in the over-budget case.
    result = dict(result)

    for k in heavy_keys or page_keys:
        if k not in result:
            continue
        v = result[k]
        if isinstance(v, (list, dict)) and not v:
            continue
        count = len(v) if hasattr(v, "__len__") else None
        del result[k]
        result[f"{k}_dropped"] = count
        if f"{k}_returned" in result:
            result[f"{k}_returned"] = 0
        if f"{k}_truncated" in result:
            result[f"{k}_truncated"] = True
        if k in page_keys:
            result["returned"] = sum(len(result[key]) for key in page_keys if key in result)
            if "count" in result:
                result["count"] = result["returned"]
            result["truncated"] = True
        result["size_truncated"] = True
        if mcp_result_size(result) <= budget:
            return result

    return _bounded_fallback(result, budget)


def fit_prefix(
    result: dict,
    length: int,
    build: Callable[[int], dict],
    *,
    budget: int = BUDGET_BYTES,
) -> dict:
    """Return `result` if it fits `budget`, else `build(n)` for the largest fitting `n <= length`.

    For keeping a useful prefix of one list or string where `enforce_budget`
    would drop the whole key. `build(n)` must grow with `n`.
    """
    if mcp_result_size(result) <= budget:
        return result
    low, high = 0, length
    while low < high:
        middle = (low + high + 1) // 2
        if mcp_result_size(build(middle)) <= budget:
            low = middle
        else:
            high = middle - 1
    return build(low)


def bounded_text(
    result: dict, txt: str, *, heavy_keys: Sequence[str] = ("txt",), offset: int | None = None
) -> dict:
    """Fit text and its warnings together. An offset opts into character paging."""
    start = max(0, offset or 0)
    chunk, total, _, _ = clip_utf8(txt[start:], MAX_TEXT_BYTES)
    if start:
        total += len(txt[:start].encode("utf-8"))
    note = "txt clipped to fit the response budget; do NOT write clipped content back"
    if result.get("note"):
        note = f"{result['note']}; {note}"

    def page(chars: int) -> dict:
        prefix = chunk[:chars]
        end = start + chars
        more = end < len(txt)
        out = {
            **result,
            "txt": prefix,
            "txt_bytes": total,
            "txt_returned_bytes": len(prefix.encode("utf-8")),
            "txt_truncated": start > 0 or more,
        }
        if out["txt_truncated"]:
            out["note"] = note
        if offset is not None:
            out["txt_total_chars"] = len(txt)
            out["txt_offset"] = start
            out["txt_next_offset"] = end if more else None
            if more:
                out["note"] = f"{note}; call again with offset={end} for the next page"
        return out

    size = len(chunk)
    return enforce_budget(fit_prefix(page(size), size, page), heavy_keys=heavy_keys)


def mcp_result_size(obj: Any) -> int:
    """Conservative SDK tool-result size, including text and structured copies."""
    text = to_json(obj, fallback=str).decode("utf-8")
    result = CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=obj,
        is_error=False,
    )
    return len(result.model_dump_json(by_alias=True, exclude_unset=True).encode("utf-8"))


def _unserializable_result(exc: Exception, budget: int) -> dict:
    return {
        "ok": False,
        "error": f"response is not JSON-serializable: {exc}"[:200],
        "size_truncated": True,
        "budget": budget,
    }


def _bounded_fallback(result: dict, budget: int) -> dict:
    """Last-resort response when `result` is serializable but still over budget
    after dropping every heavy key. Keeps only counts, never content."""
    dropped_keys = sorted(k[: -len("_dropped")] for k in result if k.endswith("_dropped"))
    remaining_key_sizes = {
        k: (len(v) if hasattr(v, "__len__") else None)
        for k, v in result.items()
        if k != "size_truncated" and not k.endswith("_dropped")
    }
    fallback = {
        "ok": False,
        "error": "response exceeded byte budget even after dropping heavy keys",
        "size_truncated": True,
        "budget": budget,
        "dropped_keys": dropped_keys,
        "remaining_key_sizes": remaining_key_sizes,
    }
    if mcp_result_size(fallback) <= budget:
        return fallback
    return {
        "ok": False,
        "error": "response exceeded byte budget even after dropping heavy keys",
        "size_truncated": True,
        "budget": budget,
    }


def clip_utf8(text: str, max_bytes: int) -> tuple[str, int, int, bool]:
    """Return text clipped at a UTF-8 boundary plus size metadata."""
    raw = text.encode("utf-8")
    total = len(raw)
    if total <= max_bytes:
        return text, total, total, False
    clipped = raw[:max_bytes].decode("utf-8", "ignore")
    return clipped, total, len(clipped.encode("utf-8")), True
