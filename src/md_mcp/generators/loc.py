"""Localisation YAML stub generator.

Returns a string suitable for writing to `localisation/english/<file>.yml`.
Per `localisation-rules.md`:

  * UTF-8 with BOM (the agent's Write must start with U+FEFF)
  * `l_english:` header
  * 1-space indent
  * No trailing version suffix on keys

This generator emits just the *content* — the agent decides whether to prepend it
to an existing file or create a new one. When creating a new file, include the
BOM byte sequence at the very start (use `bom_prefix=True`).
"""

from __future__ import annotations

import re
from typing import Sequence

from ..util.response import enforce_budget, fit_prefix

_LANG_HEADER = re.compile(r"l_[a-z_]+")
LOC_KEY = re.compile(r"[A-Za-z0-9_.\-]+")
_LOC_LINE_BREAKS = str.maketrans(
    {
        "\n": r"\n",
        "\r": r"\n",
        "\v": r"\n",
        "\f": r"\n",
        "\x1c": r"\n",
        "\x1d": r"\n",
        "\x1e": r"\n",
        "\x85": r"\n",
        "\u2028": r"\n",
        "\u2029": r"\n",
    }
)


def generate_loc_stub(
    keys: Sequence[dict],
    *,
    lang: str = "l_english",
    include_header: bool = True,
    bom_prefix: bool = False,
) -> dict:
    """Build a loc YAML payload from `[{key, value}, ...]`.

    Args:
      keys           — list of `{key, value}` dicts (extra fields ignored)
      lang           — language root (default `l_english`)
      include_header — emit `l_english:` first line; turn off to append to an
                       existing file that already has the header
      bom_prefix     — start with the UTF-8 BOM (U+FEFF) for new files

    Returns:
      {ok, txt: str}, plus {total, returned, truncated, note} when only the first
      `returned` keys fit in one response
    """
    if not _LANG_HEADER.fullmatch(lang):
        raise ValueError(f"lang must be a language header such as l_english, got {lang!r}")

    def build(count: int) -> dict:
        txt = loc_text(
            keys[:count], lang=lang, include_header=include_header, bom_prefix=bom_prefix
        )
        # `ok` is counted here, so the fitted answer still fits once it reaches the caller.
        if count == len(keys):
            return {"ok": True, "txt": txt}
        return {
            "ok": True,
            "txt": txt,
            "total": len(keys),
            "returned": count,
            "truncated": True,
            "note": (
                f"Only the first {count} keys fit. Pass the rest in another call with "
                "include_header=false and bom_prefix=false, and append its txt."
            ),
        }

    page = fit_prefix(build(len(keys)), len(keys), build)
    if page.get("returned") == 0:
        raise ValueError("keys[0].value is too long to return")
    return enforce_budget(page, heavy_keys=("txt",))


def loc_text(
    keys: Sequence[dict], *, lang: str, include_header: bool, bom_prefix: bool = False
) -> str:
    """The YAML text for `[{key, value}, ...]`. Raises ValueError for a bad key or value."""
    parts: list[str] = []
    if include_header:
        parts.append(f"{lang}:")
    for i, entry in enumerate(keys):
        k = entry.get("key")
        v = entry.get("value")
        if not isinstance(k, str) or not LOC_KEY.fullmatch(k):
            raise ValueError(f"keys[{i}].key must be a localisation key, got {k!r}")
        if not isinstance(v, str):
            raise ValueError(f"keys[{i}].value must be a string, got {v!r}")
        parts.append(f' {k}: "{_escape(v)}"')
    body = "\n".join(parts) + "\n"
    return "\ufeff" + body if bom_prefix else body


def _escape(value: str) -> str:
    """Escape embedded quotes and backslashes per HOI4 loc YAML rules.

    The format treats `\"` and `\\\\` as escapes — see `localisation-rules.md`.
    Physical separators recognized by ``str.splitlines()`` become the `\\n` loc escape.
    """
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\r\n", "\n")
    return escaped.translate(_LOC_LINE_BREAKS)
