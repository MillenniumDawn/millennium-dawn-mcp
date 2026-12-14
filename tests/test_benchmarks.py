"""Smoke tests for the live cache benchmark's MCP client."""

from __future__ import annotations

import asyncio

import pytest


def test_live_cache_sample_uses_current_sdk(fake_mod_root, cache_dir):
    pytest.importorskip("resource", reason="cache benchmark requires Unix resource accounting")
    from benchmarks.cache_paths import _live_sample

    focus = fake_mod_root / "common/national_focus/test.txt"
    focus.write_text(
        "focus_tree = { id = ISR focus = { id = ISR_root x = 0 y = 0 } }",
        encoding="utf-8",
    )

    sample = asyncio.run(asyncio.wait_for(_live_sample(fake_mod_root, cache_dir), timeout=20))

    assert sample["node_count"] == 1
    assert len(sample["payload_sha256"]) == 64


@pytest.mark.parametrize(
    ("query", "count_key"), [("check_refs", "total_duplicate_icons"), ("scripted_loc", "total")]
)
def test_reference_query_over_stdio(fake_mod_root, cache_dir, query, count_key):
    pytest.importorskip("resource", reason="cache benchmark requires Unix resource accounting")
    from benchmarks.cache_paths import _live_sample

    if query == "check_refs":
        path = fake_mod_root / "common/national_focus/05_usa.txt"
        path.write_text("focus = { id = USA_a icon = A } focus = { id = USA_b icon = A }")
    else:
        path = (
            fake_mod_root
            / "common/scripted_localisation"
            / "00_MD_politicsview_scripted_localisation.txt"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("defined_text = {\n name = GetExample\n}\n")

    sample = asyncio.run(asyncio.wait_for(_live_sample(fake_mod_root, cache_dir, query), 20))

    assert sample[count_key] == 1
    assert len(sample["payload_sha256"]) == 64
