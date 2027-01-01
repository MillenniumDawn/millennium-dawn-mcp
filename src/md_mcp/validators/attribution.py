"""Resolve a validator issue back to a mod-relative file path.

`Issue.file` is not uniform across the suite. `validator_common.py` reverse-
engineers the field from the message text with four location regexes and falls
back to `""` when none match, so the shape depends on how a given check happened
to phrase itself: mod-relative for most, `os.path.basename(...)` for some, empty
for others, the literal `"unknown"` for a few. Nine upstream modules emit more
than one shape, so a per-validator lookup table can't express it.

This resolves by shape instead, against an index of the mod's real files:

  1. an exact mod-relative path wins outright
  2. a partial path (bare basename, or trailing segments) resolves if it matches
     exactly one file in the validator's own directories, or exactly one of the
     files that the run was limited to
  3. an empty or placeholder field falls back to file names in the message,
     resolved the same way
  4. anything ambiguous or unrecognised stays unattributed

A finding about several files, such as a duplicate ID, is reported at one of them.
The message gives the other places, and `files` returns those too.

Step 2 looks in the validator's own directories because, mod-wide, 14% of `.txt`
files share a basename (`USA.txt` lives in seven directories). Names that still
fit several files are detected here and refused rather than guessed.

The runner shares one instance with lint; its file list refreshes at most once
every two seconds.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Collection, Optional, Sequence

from ..indexes.base import StaleCheck
from ..util.git import GitError, run_git

# Extensions the validator suite reports on. Bounds the message scrape so prose
# like "1.13.*" or "ALG.2001" can't be mistaken for a filename.
_SCRIPT_EXTS = ("txt", "yml", "gfx", "gui", "lua")

# Where a file name ends, and whether a line number follows.
_NAME_END_RE = re.compile(r"\.(?:" + "|".join(_SCRIPT_EXTS) + r")\b(?P<line>:\d)?", re.IGNORECASE)
_NAME_START_RE = re.compile(r"[\s'\"(\[=@,;:]")

# Values that mean "no location", not a real path.
_PLACEHOLDERS = frozenset({"", "unknown", "none", "n/a", "-"})

# Fallback scan roots when the mod isn't a git checkout. Keeps the walk off
# resources/ and docs/, which validators never report against.
_WALK_ROOTS = ("common", "events", "history", "interface", "localisation", "gfx", "map")

# These validators name a file of their own folder without the folder. A country's decision,
# event and country files often have the same name, such as `Cuba.txt`.
BARE_NAME_FOLDERS = {
    "decisions": ("common/decisions/",),
    "events": ("events/",),
    "factions": ("common/factions/",),
}


class IssueAttributor:
    """Maps validator issues onto mod-relative paths with a lazy, TTL-refreshed index."""

    def __init__(self, mod_root: Path, submod_root: Optional[Path] = None):
        self.mod_root = Path(mod_root)
        self.submod_root = Path(submod_root) if submod_root is not None else None
        self._index: Optional[dict[str, list[str]]] = None
        self._path_set: Optional[frozenset[str]] = None
        self._stale_check = StaleCheck()

    def resolve(
        self, issue: dict, scan_prefixes: Sequence[str] = (), scope: Collection[str] = ()
    ) -> Optional[str]:
        """Return the mod-relative path this issue belongs to, or None."""
        return next(iter(self.files(issue, scan_prefixes, scope)), None)

    def files(
        self, issue: dict, scan_prefixes: Sequence[str] = (), scope: Collection[str] = ()
    ) -> list[str]:
        """Return every file this issue is about, starting with the one it belongs to.

        `scope` holds the files that the validator was limited to. When several files
        have the name in the issue, the one in scope is meant. When several of those are
        in scope, the name comes first, without a folder.
        """
        if self._stale_check.should_check():
            self._path_set = None
            self._index = None
        raw = (issue.get("file") or "").strip()
        message = issue.get("message") or ""
        candidate = normalize_path(raw)

        if not candidate or candidate.lower() in _PLACEHOLDERS:
            return self._files_named_in(message, scan_prefixes, scope)
        found = _meant(candidate, self._match_suffix(candidate, scan_prefixes), scope)
        if not found:
            if "/" not in candidate:
                return []
            # Directory component means it's already a mod-relative path, even if
            # the file is gone. Hand it back and let the scope test drop it; only
            # values we genuinely can't place count as unattributed.
            found = [candidate]
        others = self._files_named_in(message, scan_prefixes, scope, with_line=True)
        return list(dict.fromkeys([*found, *others]))

    # ------------------------------------------------------------------

    def _files_named_in(
        self,
        message: str,
        scan_prefixes: Sequence[str],
        scope: Collection[str],
        *,
        with_line: bool = False,
    ) -> list[str]:
        """Return the files the message names, or only those it gives a line in."""
        found: dict[str, None] = {}
        for end in _NAME_END_RE.finditer(message):
            if with_line and not end["line"]:
                continue
            text = message[: end.start("line") if end["line"] else end.end()]
            # Names can hold spaces, so the longest one that exists wins.
            for start in (0, *(m.end() for m in _NAME_START_RE.finditer(text))):
                name = normalize_path(text[start:])
                matches = self._match_suffix(name, scan_prefixes)
                if matches:
                    found.update(dict.fromkeys(_meant(name, matches, scope)))
                    break
        return list(found)

    def _match_suffix(self, partial: str, scan_prefixes: Sequence[str]) -> list[str]:
        if partial in self._paths():
            return [partial]
        candidates = self._index_by_basename().get(os.path.basename(partial), [])
        if scan_prefixes:
            prefixes = tuple(scan_prefixes)
            candidates = [c for c in candidates if c.startswith(prefixes)]
        return [c for c in candidates if c.endswith("/" + partial)]

    def _index_by_basename(self) -> dict[str, list[str]]:
        if self._index is None:
            self._index = {}
            for p in self._paths():
                self._index.setdefault(os.path.basename(p), []).append(p)
        return self._index

    def _paths(self) -> frozenset[str]:
        """Every mod-relative file path. Built once, then O(1) membership."""
        if self._path_set is None:
            self._path_set = frozenset(_list_mod_files(self.mod_root, self.submod_root))
        return self._path_set


def _meant(name: str, matches: list[str], scope: Collection[str]) -> list[str]:
    """Return the one file that `name` stands for, or `name` and all its files in scope."""
    if len(matches) > 1:
        matches = [path for path in matches if path in scope]
    return [name, *matches] if len(matches) > 1 else matches


def normalize_path(value: str) -> str:
    """Posix separators, no `./` prefix — the shape the prefix matchers expect."""
    value = value.replace("\\", "/").strip()
    while value.startswith("./"):
        value = value[2:]
    return value


def _list_mod_files(mod_root: Path, submod_root: Optional[Path] = None) -> tuple[str, ...]:
    """Every active-worktree-relative file path, using the submod git repo when set."""
    git_root = submod_root or mod_root
    try:
        # --others picks up files the user just created; lint's changed-file
        # scope includes them, so attribution has to see them too.
        listed = run_git(
            ["ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=git_root,
            timeout=60,
        )
    except GitError:
        listed = b""
    paths = tuple(p for p in listed.decode("utf-8", "replace").split("\0") if p)
    if paths:
        return paths

    out: list[str] = []
    for root_name in _WALK_ROOTS:
        root = git_root / root_name
        if not root.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(root):
            rel_dir = os.path.relpath(dirpath, git_root).replace(os.sep, "/")
            out.extend(f"{rel_dir}/{f}" for f in filenames)
    return tuple(out)
