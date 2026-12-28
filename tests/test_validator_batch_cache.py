"""Input invalidation and failure handling for full-suite result reuse."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from md_mcp.validators.batch_cache import BatchCache


@pytest.fixture
def cache(fake_mod_root, monkeypatch):
    monkeypatch.delenv("MD_NO_CACHE", raising=False)
    return BatchCache(fake_mod_root)


def _run(names):
    return [{"validator": name, "ok": True, "elapsed_s": 1.0} for name in names]


@pytest.mark.parametrize(
    "relative",
    [
        "common/scripted_effects/new.txt",
        "common/defines/new.lua",
        "events/new.txt",
        "history/units/new.txt",
        "interface/new.gfx",
        "gfx/entities/new.asset",
        "gfx/models/unit/new.gfx",
        "localisation/english/new.yml",
        "tools/validation/vanilla_entities.txt",
        "tools/linting/helper.py",
        "tools/shared_utils.py",
        "validation_config.json",
    ],
)
def test_input_changes_invalidate_even_with_same_size_and_mtime(cache, fake_mod_root, relative):
    def elapsed():
        return cache.run(["oob_units"], _run)[0]["elapsed_s"]

    assert elapsed() == 1.0
    assert elapsed() == 0.0
    source = fake_mod_root / relative
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"abc")
    assert elapsed() == 1.0
    stamp = source.stat()
    source.write_bytes(b"xyz")
    os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert elapsed() == 1.0
    assert elapsed() == 0.0
    source.unlink()
    assert elapsed() == 1.0


def test_edit_during_batch_reruns_hits_and_does_not_seed_next_run(cache, fake_mod_root):
    names = ["equipment_variants", "other", "scripted_params"]
    assert cache.run(names, _run) == _run(names)
    calls = []

    def edit(pending):
        calls.append(pending)
        if "other" in pending:
            (fake_mod_root / "events" / "new.txt").write_bytes(b"changed")
        return _run(pending)

    assert cache.run(names, edit) == _run(names)
    assert calls == [["other"], ["equipment_variants", "scripted_params"]]
    assert cache.run(names, _run) == _run(names)


def test_failures_and_oversized_results_are_retried(cache):
    names = ["oob_units", "scripted_params", "influence_reads"]

    def first(pending):
        results = _run(pending)
        results[0].update(ok=False, error="crashed")
        results[1]["issues"] = [{"message": "x" * 300_000}]
        return results

    initial = cache.run(names, first)
    assert not initial[0]["ok"]
    assert len(initial[1]["issues"][0]["message"]) == 300_000
    retry = cache.run(names, _run)
    assert retry[:2] == _run(names[:2])
    assert retry[2]["elapsed_s"] == 0.0


def test_no_cache_bypasses_existing_results_and_input_errors_fail_open(
    cache, fake_mod_root, monkeypatch
):
    names = ["equipment_variants"]
    assert cache.run(names, _run) == _run(names)
    monkeypatch.setenv("MD_NO_CACHE", "1")
    assert cache.run(names, _run) == _run(names)
    monkeypatch.delenv("MD_NO_CACHE")
    read = Path.open

    def unreadable(path, *args, **kwargs):
        if path == fake_mod_root / "events" / "test_events.txt":
            raise PermissionError("unreadable")
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", unreadable)
    assert cache.run(names, _run) == _run(names)


@pytest.mark.parametrize("relative", ["events/linked.txt", "gfx"])
def test_linked_inputs_bypass_reuse(cache, fake_mod_root, tmp_path, relative):
    link = fake_mod_root / relative
    target = tmp_path / "outside"
    target.mkdir()
    link.symlink_to(target, target_is_directory=True)
    names = ["oob_units"]
    assert cache.run(names, _run) == cache.run(names, _run) == _run(names)
