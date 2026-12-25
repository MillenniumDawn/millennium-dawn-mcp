"""Pick content from the real Millennium-Dawn checkout by what it holds.

The integration suite runs against Millennium-Dawn's moving main. A test names the
file it would like, and gets another one that fits when that file is renamed,
removed or rewritten there.
"""

from __future__ import annotations

import functools
import re
import shutil
import warnings
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

_FOCUS_DIR = "common/national_focus"
_TREE = re.compile(r"^focus_tree\s*=", re.M)
_SHARED_IMPORT = re.compile(r"^\s+shared_focus\s*=\s*\w", re.M)
_TAGGED_ID = re.compile(r"^\s*id\s*=\s*([A-Z][A-Z0-9]{2})_\w", re.M)


def script_file(
    mod_root: Path, preferred: str, fits: Callable[[str], object] = lambda _text: True
) -> str:
    """Return `preferred` while it fits, else the largest file of its kind beside it that does."""
    wanted = mod_root / preferred
    others = sorted(
        (path for path in wanted.parent.glob(f"*{wanted.suffix}") if path != wanted),
        key=lambda path: (-path.stat().st_size, path.name),
    )
    for path in (wanted, *others):
        if path.is_file() and fits(path.read_text(encoding="utf-8-sig")):
            return path.relative_to(mod_root).as_posix()
    raise AssertionError(f"No {wanted.suffix} file in {wanted.parent} fits this test")


def focus_file(mod_root: Path, preferred: str, *, imports: bool | None = None) -> str:
    """Return a focus tree file with country-tagged ids, and shared imports when asked."""

    def fits(text: str) -> bool:
        return bool(
            _TREE.search(text)
            and _TAGGED_ID.search(text)
            and imports in (None, bool(_SHARED_IMPORT.search(text)))
        )

    return script_file(mod_root, f"{_FOCUS_DIR}/{preferred}", fits)


def focus_tag(mod_root: Path, relpath: str) -> str:
    """Return the country tag most focus ids in the file carry."""
    tags = Counter(_TAGGED_ID.findall((mod_root / relpath).read_text(encoding="utf-8-sig")))
    return tags.most_common(1)[0][0]


@functools.lru_cache(maxsize=1)
def busiest_tooltip(mod_root: Path) -> str:
    """Return the localisation key the mod's focuses and events use most as a tooltip."""
    keys: Counter[str] = Counter()
    for directory in (_FOCUS_DIR, "events"):
        for path in (mod_root / directory).glob("*.txt"):
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            keys.update(re.findall(r"\bcustom_effect_tooltip\s*=\s*(\w+)", text))
    return keys.most_common(1)[0][0]


def copy_tools(real_mod_root: Path, mod_root: Path) -> None:
    """Copy the mod's tooling, so a new import in one script needs no change here."""
    shutil.copytree(
        real_mod_root / "tools",
        mod_root / "tools",
        ignore=shutil.ignore_patterns("tests", "__pycache__", ".*"),
        dirs_exist_ok=True,
    )
    shutil.copy(real_mod_root / "validation_config.json", mod_root)


class UpstreamDriftWarning(UserWarning):
    """Upstream moved on from something this repo lists, and nothing broke."""


def note_drift(message: str) -> None:
    """Report drift that costs nothing yet. The nightly lists these without failing."""
    warnings.warn(message, UpstreamDriftWarning, stacklevel=2)


@contextmanager
def reference_only(what: str) -> Iterator[None]:
    """Skip when upstream reshapes an internal that only the test compares with.

    Wrap just the calls into upstream. Never wrap anything the server itself uses:
    that has to fail.
    """
    try:
        yield
    except (ImportError, AttributeError, KeyError, TypeError) as error:
        pytest.skip(f"upstream changed {what}, nothing to compare with: {error!r}")
