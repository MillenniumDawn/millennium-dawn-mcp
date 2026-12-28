"""Reuse small results of checkout-only validators within one server session."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from collections.abc import Callable
from pathlib import Path

# Only unscoped checks with known local inputs. Never reuse live-install or diff checks.
_REUSABLE = frozenset({"equipment_variants", "influence_reads", "oob_units", "scripted_params"})
_MAX_RESULT_BYTES = 256 * 1024
_INPUTS = {
    "common": (".txt", ".lua"),
    "events": (".txt",),
    "history": (".txt",),
    "tools": (".py", ".json", ".txt"),
    "validation_config.json": (".json",),
    "interface": (".gfx",),
    "gfx/entities": (".asset", ".gfx"),
    "gfx/models": (".asset", ".gfx"),
    "localisation/english": (".yml",),
}


def _fingerprint(root: Path) -> bytes | None:
    """Cover the four checks' shared scripts, OOB assets, validator code and manifests."""
    digest = hashlib.sha256()

    def visit(path: Path, suffixes: tuple[str, ...], info: os.stat_result) -> None:
        if stat.S_ISLNK(info.st_mode) or path.is_junction():
            raise ValueError("linked validator input")
        if stat.S_ISDIR(info.st_mode):
            digest.update(os.fsencode(path) + b"/\0")
            for child in sorted(path.iterdir()):
                visit(child, suffixes, child.lstat())
        elif path.suffix.lower() in suffixes:
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("non-file validator input")
            digest.update(os.fsencode(path) + b"\0")
            digest.update(str(info.st_ctime_ns).encode() + b"\0")
            with path.open("rb") as stream:
                digest.update(hashlib.file_digest(stream, "sha256").digest())

    try:
        for relative, suffixes in _INPUTS.items():
            path = root / relative
            if path.parent.is_symlink() or path.parent.is_junction():
                return None
            try:
                info = path.lstat()
            except FileNotFoundError:
                continue
            visit(path, suffixes, info)
    except OSError, RecursionError, ValueError:
        return None
    return digest.digest()


def _pack(results: dict[str, dict]) -> dict[str, bytes]:
    saved = {}
    for name, result in results.items():
        if name in _REUSABLE and result.get("ok"):
            packed = json.dumps({**result, "elapsed_s": 0.0}).encode()
            if len(packed) <= _MAX_RESULT_BYTES:
                saved[name] = packed
    return saved


class BatchCache:
    """Keep one stable input generation, never a validator instance or a mutable result."""

    def __init__(self, root: Path):
        self.root = root
        self._last: tuple[bytes, dict[str, bytes]] | None = None

    def run(self, names: list[str], execute: Callable[[list[str]], list[dict]]) -> list[dict]:
        """Run misses in order. Discard hits if an edit overlaps the batch."""
        if (
            os.getenv("MD_NO_CACHE") == "1"
            or _REUSABLE.isdisjoint(names)
            or len(set(names)) != len(names)
        ):
            return execute(names)
        before = _fingerprint(self.root)
        previous = self._last
        self._last = None
        if before is None:
            return execute(names)
        saved = previous[1] if previous and previous[0] == before else {}
        hits = [name for name in names if name in saved]
        pending = [name for name in names if name not in saved]
        results = dict(zip(pending, execute(pending), strict=True))
        if pending and _fingerprint(self.root) != before:
            results.update(zip(hits, execute(hits), strict=True))
        else:
            try:
                results.update({name: json.loads(saved[name]) for name in hits})
            except ValueError:
                results.update(zip(hits, execute(hits), strict=True))
            self._last = before, _pack(results)
        return [results[name] for name in names]
