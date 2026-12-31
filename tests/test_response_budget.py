"""Tests for the response-shaping helpers: pagination and the byte budget."""

from __future__ import annotations

import pytest

from md_mcp.util.response import (
    BUDGET_BYTES,
    MAX_TEXT_BYTES,
    bounded_text,
    clip_utf8,
    coerce_int,
    enforce_budget,
    fit_prefix,
    paginate,
)
from tests.support.mcp_protocol import mcp_result_size


def _byte_size(obj: object) -> int:
    return mcp_result_size(obj)


@pytest.mark.parametrize(
    ("count", "offset", "limit", "sliced", "truncated"),
    [
        (10, 2, 3, [2, 3, 4], True),
        (5, 0, 10, [0, 1, 2, 3, 4], False),
        (5, 0, 5, [0, 1, 2, 3, 4], False),
        (5, -2, 2, [0, 1], True),
        (5, 0, -1, [], True),
        (5, 0, 0, [], True),
        (0, 0, -1, [], False),
        (300, 0, None, list(range(200)), True),
        (10, 0, "3", [0, 1, 2], True),
        (10, 0, 3.5, [0, 1, 2], True),
        (10, None, 3, [0, 1, 2], True),
        (10, "2", 3, [2, 3, 4], True),
        (10, 2.9, 3, [2, 3, 4], True),
        (5, "-3", 2, [0, 1], True),
    ],
)
def test_paginate(count, offset, limit, sliced, truncated):
    assert paginate(list(range(count)), offset=offset, limit=limit) == (sliced, truncated, count)


@pytest.mark.parametrize(
    ("offset", "limit", "name"),
    [
        (0, "not-a-number", "limit"),
        (0, float("inf"), "limit"),
        (0, float("nan"), "limit"),
        ("not-a-number", 3, "offset"),
    ],
)
def test_paginate_rejects_bounds_it_cannot_coerce(offset, limit, name):
    with pytest.raises(ValueError, match=name):
        paginate(list(range(5)), offset=offset, limit=limit)


def test_coerce_int_rejects_bool_pass_through_but_still_coerces():
    # bool is an int subclass; coerce_int explicitly excludes it from the
    # pass-through branch but still routes it through the float path, so
    # True/False coerce to plain ints 1/0 rather than being rejected.
    assert coerce_int(True, name="limit", default=0) == 1
    assert coerce_int(False, name="limit", default=0) == 0
    assert type(coerce_int(True, name="limit", default=0)) is int


def test_enforce_budget_pass_through_when_small():
    result = {"ok": True, "items": list(range(5))}
    out = enforce_budget(result, heavy_keys=("items",))
    assert out is result
    assert "size_truncated" not in out


def test_enforce_budget_default_constant_is_sane():
    assert BUDGET_BYTES >= 50_000


def test_enforce_budget_drops_heavy_keys_on_a_copy():
    result = {"ok": True, "items": ["x" * 50_000]}
    before = dict(result)

    out = enforce_budget(result, budget=1000, heavy_keys=("absent", "items"))

    assert out == {"ok": True, "items_dropped": 1, "size_truncated": True}
    assert result == before


def test_enforce_budget_resets_counters_of_a_dropped_key():
    result = {
        "ok": True,
        "items": ["x" * 50_000],
        "items_returned": 1,
        "items_truncated": False,
        "other_returned": 3,
    }

    out = enforce_budget(result, budget=1000, heavy_keys=("items",))

    assert out["items_returned"] == 0
    assert out["items_truncated"] is True
    assert out["other_returned"] == 3


def test_enforce_budget_keeps_the_longest_page_of_a_list():
    items = ["x" * 10] * 200
    result = {
        "total": 500,
        "returned": 200,
        "count": 200,
        "truncated": False,
        "items_returned": 200,
        "items_truncated": False,
        "limit": 200,
        "items": items,
    }

    out = enforce_budget(result, budget=2000, page_keys=("items",))

    kept = len(out["items"])
    assert 0 < kept < 200
    assert out == {
        "total": 500,
        "returned": kept,
        "count": kept,
        "truncated": True,
        "items_returned": kept,
        "items_truncated": True,
        "limit": kept,
        "items": items[:kept],
        "items_dropped": 200 - kept,
        "size_truncated": True,
    }
    assert _byte_size(out) <= 2000 < _byte_size({**out, "items": items[: kept + 1]})
    assert result["items"] is items


def test_enforce_budget_cuts_neighbouring_lists_to_one_length():
    result: dict = {
        "long": [f"l{n}" for n in range(300)],
        "wide": [f"w{n}" + "x" * 40 for n in range(100)],
        "short": ["s0", "s1"],
        "limit": 300,
    }

    out = enforce_budget(result, budget=3000, heavy_keys=("long", "wide", "short"))

    kept = len(out["wide"])
    assert 2 < kept < 100
    assert out["wide"] == result["wide"][:kept]
    assert out["long"] == result["long"][:kept]
    assert out["short"] == result["short"]
    # The next page of every list starts at the same offset.
    assert out["limit"] == kept
    assert (out["long_dropped"], out["wide_dropped"]) == (300 - kept, 100 - kept)
    assert "short_dropped" not in out


def test_enforce_budget_cuts_a_dict_only_when_its_entries_are_counted():
    entries = {f"country_{n}": "x" * 20 for n in range(100)}
    result = {"page": entries, "page_returned": 100, "record": entries}

    out = enforce_budget(result, budget=2000, heavy_keys=("record", "page"))

    assert "record" not in out
    assert out["record_dropped"] == 100
    kept = out["page_returned"]
    assert 0 < kept < 100
    assert list(out["page"]) == list(entries)[:kept]
    assert out["page_dropped"] == 100 - kept


def test_enforce_budget_recounts_pages_before_deciding_what_else_to_drop():
    result = {"first": ["x" * 5000], "second": ["keep"], "returned": 2, "truncated": False}
    expected = {
        "first_dropped": 1,
        "second": ["keep"],
        "returned": 1,
        "truncated": True,
        "size_truncated": True,
    }

    out = enforce_budget(result, budget=_byte_size(expected), page_keys=("first", "second"))

    assert out == expected
    assert result["returned"] == 2
    assert result["truncated"] is False


def test_enforce_budget_keeps_empty_pages_when_another_list_overflows():
    result = {"items": [], "items_returned": 0, "items_truncated": False, "errors": ["x" * 5000]}
    out = enforce_budget(result, budget=1000, heavy_keys=("items", "errors"))

    assert out["errors_dropped"] == 1
    assert out["items"] == []
    assert out["items_returned"] == 0
    assert out["items_truncated"] is False


@pytest.mark.parametrize("empty", [{}, []], ids=["dict", "list"])
def test_enforce_budget_keeps_empty_containers(empty):
    result = {"economy": empty, "economy_returned": 0, "economy_truncated": False}
    result["errors"] = ["x" * 5000]
    out = enforce_budget(result, budget=1000, heavy_keys=("economy", "errors"))

    assert out["errors_dropped"] == 1
    assert out["economy"] == empty
    assert "economy_dropped" not in out
    assert out["economy_truncated"] is False


def test_enforce_budget_measures_utf8_bytes_not_chars():
    # 400 three-byte characters: about 425 chars of JSON, but about 1225 bytes.
    result = {"ok": True, "items": ["€" * 400]}
    out = enforce_budget(result, budget=1000, heavy_keys=("items",))
    assert out.get("size_truncated") is True
    assert "items" not in out
    assert out.get("items_dropped") == 1
    assert _byte_size(out) <= 1000


def test_enforce_budget_circular_reference_returns_bounded_error():
    circular: dict = {"ok": True}
    circular["self"] = circular
    out = enforce_budget(circular, budget=1000)
    assert out.get("ok") is False
    assert out.get("size_truncated") is True
    assert "error" in out
    assert _byte_size(out) <= 1000


@pytest.mark.parametrize(
    ("result", "heavy_keys", "lists_remaining_keys"),
    [
        ({"ok": True, "notes": "x" * 5000}, (), True),
        ({"ok": True, "items": ["x" * 100], "notes": "y" * 5000}, ("items",), True),
        # So many keys that the fallback's own per-key listing is over budget.
        ({f"key_{n}": "x" * 20 for n in range(200)}, (), False),
    ],
)
def test_enforce_budget_falls_back_when_drops_are_not_enough(
    result, heavy_keys, lists_remaining_keys
):
    out = enforce_budget(result, budget=1000, heavy_keys=heavy_keys)
    assert out.get("size_truncated") is True
    assert out.get("ok") is False
    assert ("remaining_key_sizes" in out) is lists_remaining_keys
    assert _byte_size(out) <= 1000


def test_fit_prefix_returns_result_untouched_when_it_fits():
    result = {"ok": True, "items": ["a", "b"]}

    def build(count: int) -> dict:
        raise AssertionError("build must not run when the result already fits")

    assert fit_prefix(result, 2, build, budget=1000) is result


def test_fit_prefix_keeps_the_longest_prefix_that_fits():
    items = ["x" * 10] * 50
    result = {"ok": True, "items": items}

    def build(count: int) -> dict:
        return {**result, "truncated": True, "items": items[:count]}

    out = fit_prefix(result, len(items), build, budget=1500)
    kept = len(out["items"])
    assert 0 < kept < len(items)
    assert out["truncated"] is True
    assert _byte_size(out) <= 1500
    assert _byte_size(build(kept + 1)) > 1500


def test_fit_prefix_never_tries_more_items_than_the_budget_has_bytes_for():
    sizes = []

    def build(count: int) -> dict:
        sizes.append(count)
        return {"items": [1] * min(count, 5000)}

    out = fit_prefix(build(10**9), 10**9, build, budget=1000)

    assert 0 < len(out["items"]) < 500
    assert max(sizes[1:]) <= 500


def test_fit_prefix_returns_the_empty_prefix_when_nothing_fits():
    result = {"txt": "é" * 500}
    out = fit_prefix(result, 500, lambda chars: {"txt": result["txt"][:chars]}, budget=5)
    assert out == {"txt": ""}


@pytest.mark.parametrize(
    ("text", "max_bytes", "expected"),
    [
        ("héllo", 6, ("héllo", 6, 6, False)),
        # Five bytes would split the third two-byte character, so it is dropped whole.
        ("éééé", 5, ("éé", 8, 4, True)),
    ],
)
def test_clip_utf8_cuts_on_a_character_boundary(text, max_bytes, expected):
    assert clip_utf8(text, max_bytes) == expected


def test_bounded_text_caps_txt_to_fit_the_duplicated_mcp_payload():
    out = bounded_text(
        {"ok": True, "kind": "focus", "changed": False},
        "x" * 50_000,
    )

    assert out["txt_truncated"] is True
    assert _byte_size(out) <= BUDGET_BYTES
    assert len(out["txt"]) < 50_000


def test_bounded_text_binary_search_trims_txt_beside_large_metadata():
    out = bounded_text(
        {"ok": True, "kind": "focus", "changed": False, "junk": "y" * 49_000},
        "x" * 2_000,
    )

    assert out["txt_truncated"] is True
    assert 0 < len(out["txt"]) < 2_000
    assert _byte_size(out) <= BUDGET_BYTES


def test_bounded_text_returns_bounded_fallback_when_nothing_fits():
    junk = "y" * 99_900
    out = bounded_text(
        {"ok": True, "kind": "focus", "changed": False, "junk": junk},
        "x" * 2_000,
    )

    assert _byte_size(out) <= BUDGET_BYTES
    assert "exceeded byte budget" in out["error"]


@pytest.mark.parametrize("text", ["", "small é\n", "x" * MAX_TEXT_BYTES])
def test_bounded_text_preserves_complete_text_and_existing_note(text):
    out = bounded_text({"ok": True, "note": "Keep the BOM", "warnings": ["review"]}, text)

    assert out == {
        "ok": True,
        "note": "Keep the BOM",
        "warnings": ["review"],
        "txt": text,
        "txt_bytes": len(text.encode("utf-8")),
        "txt_returned_bytes": len(text.encode("utf-8")),
        "txt_truncated": False,
    }


def test_bounded_text_keeps_the_longest_json_prefix_and_existing_diagnostics():
    text = "é\x01" * 20_000
    out = bounded_text({"ok": True, "note": "Keep the BOM", "warnings": ["review"]}, text)

    assert 0 < len(out["txt"]) < len(text)
    assert text.startswith(out["txt"])
    assert out["txt_truncated"] is True
    assert out["txt_bytes"] == len(text.encode("utf-8"))
    assert out["txt_returned_bytes"] == len(out["txt"].encode("utf-8"))
    assert out["warnings"] == ["review"]
    assert out["note"].startswith("Keep the BOM; ")
    assert "do NOT write clipped content back" in out["note"]
    assert _byte_size(out) <= BUDGET_BYTES
    longer = text[: len(out["txt"]) + 1]
    assert (
        _byte_size({**out, "txt": longer, "txt_returned_bytes": len(longer.encode("utf-8"))})
        > BUDGET_BYTES
    )


def test_bounded_text_dropped_payload_does_not_claim_returned_bytes():
    out = bounded_text(
        {"ok": True, "warnings": ["x" * BUDGET_BYTES]},
        "text",
        heavy_keys=("txt", "warnings"),
    )

    assert out["ok"] is True
    assert "txt" not in out
    assert out["txt_returned_bytes"] == 0
    assert out["txt_truncated"] is True
    assert out["warnings_dropped"] == 1
    assert _byte_size(out) <= BUDGET_BYTES
