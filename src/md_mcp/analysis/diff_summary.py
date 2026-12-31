"""Structured branch diff — what changed, classified by HOI4 content kind.

Runs `git diff --name-status <base>...HEAD` from the mod root, classifies each path
into a kind (focus / event / decision / idea / loc / gfx / mio / other), and for
text files where we can cheaply parse, computes added/removed IDs by diffing the
AST against the commit where the branch left `base`. What `base` has gained since
then is not a change of the branch.

Returns a flat structured summary. Designed to be consumed mid-turn so the agent
knows where to focus its review.

Safety notes (see issue #32):
  - `base` is validated before reaching git: empty or option-like values are
    rejected outright, and the value is always passed after `--end-of-options`
    so even a malicious value cannot be reinterpreted as a git flag.
  - Rename records carry both the old and new path so the base-revision ID
    comparison reads the correct file.
  - `git cat-file`, `git diff`, and parser failures are surfaced per-file rather
    than collapsed into empty text or silent exception swallowing.
  - Subprocesses are bounded by `GIT_TIMEOUT_*` so a hung git cannot wedge the
    agent tool loop.
"""

from __future__ import annotations

import re
from pathlib import Path
from subprocess import TimeoutExpired
from typing import Any, Optional, Union

from ..content_registry import CONTENT_BY_NAME, classify_content_path
from ..paradox import parse_string
from ..paradox.schema import (
    extract_decision_records,
    extract_event_records,
    extract_focus_records,
    extract_idea_records,
)
from ..util.gc_pause import gc_paused
from ..util.git import GitError, read_blobs, run_git
from ..util.response import coerce_int, enforce_budget

# 30s for `git diff` (commits, rename detection, multi-file scans).
# 30s for `git cat-file --batch` (every file a page compares, in one call).
GIT_TIMEOUT_DIFF = 30.0
GIT_TIMEOUT_READ = 30.0

# Cap stderr from git subprocesses so a noisy failure doesn't bloat responses.
GIT_ERR_MAX_BYTES = 4_000
_DIFF_EXTRACTORS = {
    "focus": extract_focus_records,
    "event": extract_event_records,
    "decision": extract_decision_records,
    "idea": extract_idea_records,
}

# Git revisions must be non-empty and must not start with `-` (option-injection).
# We further separate revs from options with `--end-of-options` at the call site
# so even a value containing spaces or unusual characters can never be parsed
# as a flag.
_REV_OK = re.compile(r"^(?!-)[A-Za-z0-9._/^~+\-]+$")


class _GitRevError(ValueError):
    """Raised when a caller-supplied revision is empty or looks like an option."""


class _GitReadError:
    """Failure record returned by `_read_texts` when git can't satisfy a request."""

    __slots__ = ("error", "error_msg")

    def __init__(self, error: str, error_msg: str = "") -> None:
        self.error = error
        self.error_msg = error_msg

    def __repr__(self) -> str:
        return f"_GitReadError(error={self.error!r}, error_msg={self.error_msg!r})"


def _validate_rev(name: str, rev: str) -> str:
    """Reject empty or option-like revisions; return the rev on success."""
    if not rev:
        raise _GitRevError(f"{name} is empty")
    if rev.startswith("-"):
        raise _GitRevError(f"{name} starts with '-' (refused to pass as a git option)")
    if "\x00" in rev or "\n" in rev:
        raise _GitRevError(f"{name} contains a control character")
    if not _REV_OK.match(rev):
        raise _GitRevError(f"{name} {rev!r} contains characters not allowed in a git revision")
    return rev


def _truncate_err(err: str) -> str:
    err = err or ""
    if len(err) > GIT_ERR_MAX_BYTES:
        return err[:GIT_ERR_MAX_BYTES] + "...[truncated]"
    return err


def _no_exit_error(verb: str, exc: GitError, timeout: float) -> str:
    """Error text for a git that never exited: missing, timed out, or unstartable."""
    if isinstance(exc.__cause__, FileNotFoundError):
        return "git not found on PATH"
    if isinstance(exc.__cause__, TimeoutExpired):
        return f"git {verb} timed out after {timeout:g}s"
    return f"git {verb} failed: {exc.reason}"


def diff_summary(
    mod_root: Path,
    base: str = "main",
    *,
    kinds: Optional[list[str]] = None,
    with_ids: bool = True,
    limit: int | float | str | None = 200,
    offset: int | float | str | None = 0,
    submod_root: Optional[Path] = None,
) -> dict:
    """Structured branch diff vs `base`.

    Args:
      kinds    — restrict to these kinds (focus/event/decision/idea/loc/gfx/mio/history/...).
                 None means no filter; an empty list matches no kinds.
      with_ids — diff added/removed IDs per returned file (parses both revs).
                 Set False for a fast file-only listing.
      limit, offset — page `files`; negative values clamp to zero.
                 `total_files` + `counts_by_kind` stay accurate, and only the
                 returned page is parsed.
    """
    try:
        limit = max(0, coerce_int(limit, name="limit", default=200))
        offset = max(0, coerce_int(offset, name="offset", default=0))
    except ValueError as exc:
        return enforce_budget({"ok": False, "error": str(exc)})
    git_root = submod_root or mod_root
    diff_records = branch_changes(git_root, base)
    if isinstance(diff_records, dict):
        return diff_records

    # `None` means "no filter" (include all kinds); an empty list means
    # "match nothing" (drop every file). Both are intentional — leave them
    # distinguishable.
    kinds_set = set(kinds) if kinds is not None else None
    counts: dict[str, int] = {}
    matched: list[tuple[dict[str, str], str]] = []

    for rec in diff_records:
        # For classification, the new path is the more useful of the two
        # (that's where the file lives now). Fall back to old_path for pure
        # deletions.
        kind = classify_content_path(rec["new_path"] or rec.get("old_path", "") or "")
        if kinds_set is not None and kind not in kinds_set:
            continue
        matched.append((rec, kind))
        counts[kind] = counts.get(kind, 0) + 1

    page = matched[offset : offset + limit]
    try:
        start = merge_base(git_root, base) if with_ids else base
    except GitError as exc:
        return {"ok": False, "error": _no_exit_error("merge-base", exc, GIT_TIMEOUT_READ)}
    files = _file_records(git_root, start, page, with_ids)
    result = enforce_budget(
        {
            "ok": True,
            "base": base,
            "total_files": len(matched),
            "files_returned": len(files),
            "offset": offset,
            "counts_by_kind": counts,
            "truncated": offset + len(files) < len(matched),
            "with_ids": with_ids,
            "files": files,
        },
        heavy_keys=("files",),
    )
    if "files_dropped" in result:
        result["truncated"] = True
    return result


def _file_records(
    git_root: Path, start: str, page: list[tuple[dict[str, str], str]], with_ids: bool
) -> list[dict]:
    """The returned files, with added/removed IDs for each kind that has an extractor."""
    compared: list[Optional[tuple[Optional[str], Optional[str]]]] = []
    for rec, kind in page:
        content = CONTENT_BY_NAME.get(kind)
        if not (with_ids and content and content.diff_extractor):
            compared.append(None)
            continue
        base_path, head_path = _compared_paths(rec)
        compared.append(
            (
                None if base_path is None else f"{start}:{base_path}",
                None if head_path is None else f"HEAD:{head_path}",
            )
        )
    specs = [spec for pair in compared if pair for spec in pair if spec is not None]
    texts = _read_texts(git_root, specs) if specs else {}

    records = []
    for (rec, kind), pair in zip(page, compared, strict=True):
        record: dict[str, Any] = {"path": rec["new_path"], "status": rec["status"], "kind": kind}
        old_path = rec.get("old_path", "")
        if old_path and old_path != rec["new_path"]:
            record["old_path"] = old_path
        if pair:
            # A side where the file does not exist has no IDs.
            base_text, head_text = ("" if spec is None else texts[spec] for spec in pair)
            record.update(_id_changes(base_text, head_text, kind))
        records.append(record)
    return records


def _id_changes(
    base_text: Union[str, _GitReadError], head_text: Union[str, _GitReadError], kind: str
) -> dict[str, Any]:
    """`added_ids` / `removed_ids` between two texts, or `id_diff` errors and no IDs."""
    errors = {
        name: text.error
        for name, text in (("base_error", base_text), ("head_error", head_text))
        if isinstance(text, _GitReadError)
    }
    if isinstance(base_text, _GitReadError) or isinstance(head_text, _GitReadError):
        return {"id_diff": errors}
    try:
        with gc_paused():
            added, removed = _diff_ids(base_text, head_text, kind)
    except (RuntimeError, ValueError, TypeError, KeyError) as exc:
        return {"id_diff": {"error": f"parser failure: {exc.__class__.__name__}: {exc}"}}
    changes = {"added_ids": added, "removed_ids": removed}
    return {name: ids for name, ids in changes.items() if ids}


def merge_base(root: Path, base: str) -> str:
    """Return the commit where the branch left `base`."""
    command = ["merge-base", "--end-of-options", base, "HEAD"]
    return run_git(command, cwd=root, timeout=GIT_TIMEOUT_READ).decode().strip()


def branch_changes(root: Path, base: str) -> list[dict[str, str]] | dict:
    """Return the complete rename-aware file list before any response limits."""
    try:
        records = _git_diff_files(root, _validate_rev("base", base))
    except _GitRevError as exc:
        return {"ok": False, "error": f"invalid base revision: {exc}"}
    if isinstance(records, list) or (isinstance(records, dict) and not records.get("ok", True)):
        return records
    return {"ok": False, "error": "git diff returned invalid output"}


def _git_diff_files(mod_root: Path, base: str) -> Any:
    """Run `git diff --name-status -z -M` and return a list of rename-aware records.

    Returns either a list of `{status, old_path, new_path}` dicts (possibly empty),
    or a dict `{"ok": False, "error": ..., "error_msg": ...}` on failure.
    """
    try:
        raw = run_git(
            ["diff", "--name-status", "-z", "-M", "--end-of-options", f"{base}...HEAD"],
            cwd=mod_root,
            timeout=GIT_TIMEOUT_DIFF,
        )
    except GitError as exc:
        if exc.exit_code is None:
            return {"ok": False, "error": _no_exit_error("diff", exc, GIT_TIMEOUT_DIFF)}
        msg = exc.detail
        # `git diff` on an unborn HEAD or unknown base prints a clear error.
        # Anything else (e.g. not a git repo) is treated as a hard failure
        # rather than a silent empty result.
        if "not a git repository" in msg.lower():
            return {"ok": False, "error": "git diff failed — is this a git repo?"}
        return {
            "ok": False,
            "error": "git diff failed",
            "error_msg": _truncate_err(msg),
        }

    return _parse_name_status_z(raw.decode("utf-8", "replace"))


def _parse_name_status_z(raw: str) -> list[dict[str, str]]:
    """Parse `git diff --name-status -z` output into rename-aware records.

    With `-z`, every record is NUL-terminated. For a non-rename (M/A/D/T) the
    shape is `STATUS\0PATH\0`. For a rename (R/C) it's `STATUS\0OLD\0NEW\0`.

    For renames we emit BOTH old_path and new_path so callers can fetch the
    correct revision at base.
    """
    if not raw:
        return []
    parts = raw.split("\x00")
    records: list[dict[str, str]] = []
    i = 0
    while i < len(parts):
        chunk = parts[i]
        if not chunk:
            i += 1
            continue
        status = chunk[0]
        i += 1
        if status in ("R", "C"):
            old_path = parts[i] if i < len(parts) else ""
            i += 1
            new_path = parts[i] if i < len(parts) else ""
            i += 1
            records.append({"status": status, "old_path": old_path, "new_path": new_path})
        else:
            # M/A/D/T and every other git status use one path. Preserve unknown
            # statuses rather than silently dropping a file if git adds a new
            # status letter.
            new_path = parts[i] if i < len(parts) else ""
            i += 1
            records.append({"status": status, "old_path": "", "new_path": new_path})
    return records


def _compared_paths(rec: dict[str, str]) -> tuple[Optional[str], Optional[str]]:
    """The base and HEAD paths whose IDs are compared; None where the file does not exist."""
    status, new_path = rec["status"], rec["new_path"]
    base_path = rec["old_path"] if status in ("R", "C") else new_path
    return (None if status == "A" else base_path, None if status == "D" else new_path)


def _read_texts(root: Path, specs: list[str]) -> dict[str, Union[str, _GitReadError]]:
    """Decode every `<rev>:<path>` in `specs`, or say why it could not be read.

    A missing file is a `_GitReadError`, never an empty string: empty text would
    read as every ID on the other side having been added or removed.
    """
    try:
        blobs = read_blobs(specs, cwd=root, timeout=GIT_TIMEOUT_READ)
    except GitError as exc:
        if exc.exit_code is None:
            failure = _GitReadError(_no_exit_error("cat-file", exc, GIT_TIMEOUT_READ))
        else:
            failure = _GitReadError("git cat-file failed", _truncate_err(exc.detail))
        return dict.fromkeys(specs, failure)
    return {
        spec: _GitReadError("file not found at this revision")
        if raw is None
        else raw.decode("utf-8-sig", "replace")
        for spec, raw in blobs.items()
    }


def _diff_ids(base_text: str, head_text: str, kind: str) -> tuple[list[str], list[str]]:
    """Return (added_ids, removed_ids) for the given content kind."""
    base_ids = set(_extract_ids(base_text, kind)) if base_text else set()
    head_ids = set(_extract_ids(head_text, kind)) if head_text else set()
    added = sorted(head_ids - base_ids)
    removed = sorted(base_ids - head_ids)
    return added, removed


def _extract_ids(text: str, kind: str) -> list[str]:
    try:
        root = parse_string(text)
    except Exception as exc:
        # Surface the failure rather than silently producing zero IDs — a
        # caller that swallows the result would otherwise conclude nothing
        # changed in this file when in fact it failed to parse.
        raise RuntimeError(f"paradox parser: {exc.__class__.__name__}: {exc}") from exc
    content = CONTENT_BY_NAME.get(kind)
    if content is None or content.diff_extractor is None:
        return []
    extractor = _DIFF_EXTRACTORS[content.diff_extractor]
    return [record["id"] for record in extractor(root)]
