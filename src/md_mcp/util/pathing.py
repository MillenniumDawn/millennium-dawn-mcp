"""Mod-root discovery.

A configured mod root is used or reported as wrong. Without one, the server looks for
  1. a directory containing **both** `descriptor.mod` and `tools/validation/`, from `cwd` upwards
  2. `Millennium-Dawn/` in `cwd` and `cwd`'s parent
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Callable, Collection, Iterable

from .encoding import read_text


class ModRootNotFound(RuntimeError):
    """No usable `Millennium-Dawn` checkout was configured or found."""


class PathAccessError(ValueError):
    """A user-supplied path escapes the allowed content roots or fails a file check."""


def find_mod_root(
    explicit: str | Path | None = None,
    start: Path | None = None,
    *,
    source: str = "--mod-root",
) -> Path:
    """Return the configured mod root, or look for one around `start` when none is configured.

    A wrong `explicit` raises ModRootNotFound instead of falling back, or the server would
    answer for another checkout. `source` names its setting in the message.
    """
    if explicit is not None:
        if not isinstance(explicit, (str, Path)) or not str(explicit).strip():
            raise ModRootNotFound(f"{source} must be a nonempty path")
        root = Path(explicit).expanduser().resolve()
        if _looks_like_mod_root(root):
            return root
        raise ModRootNotFound(
            f"{source} is not a Millennium-Dawn checkout: {root}\n"
            "It must have descriptor.mod and tools/validation/."
        )

    attempts: list[str] = []
    cwd = (start or Path.cwd()).resolve()
    for parent in [cwd, *cwd.parents]:
        if _looks_like_mod_root(parent):
            return parent
    attempts.append(
        f"walk-up from cwd ({cwd}): no parent had both descriptor.mod and tools/validation/"
    )

    for base in (cwd, cwd.parent):
        candidate = base / "Millennium-Dawn"
        if _looks_like_mod_root(candidate):
            return candidate
    attempts.append(f"./Millennium-Dawn and ../Millennium-Dawn relative to {cwd}: not found")

    msg = "Could not locate Millennium-Dawn mod root. Tried:\n  - " + "\n  - ".join(attempts)
    msg += "\n\nSet MD_MOD_ROOT, pass --mod-root, or run from inside the mod tree."
    raise ModRootNotFound(msg)


def _looks_like_mod_root(p: Path) -> bool:
    return p.is_dir() and (p / "descriptor.mod").exists() and (p / "tools" / "validation").is_dir()


def roots_for(
    mod_root: Path, vanilla_path: Path | None, submod_root: Path | None = None
) -> list[Path]:
    """Content roots in resolution order: submod, mod, then vanilla."""
    roots: list[Path] = []
    if submod_root is not None:
        roots.append(submod_root)
    roots.append(mod_root)
    if vanilla_path is not None:
        roots.append(vanilla_path)
    return roots


def replaced_by_mod(roots: Iterable[Path]) -> Callable[[Path], bool]:
    """A test for files the game skips because a root before theirs replaces their folder.

    A `replace_path` line in `descriptor.mod` covers the files directly in the folder, but
    not those in its subfolders.
    """
    replaced: set[str] = set()
    hidden: set[str] = set()
    for root in roots:
        hidden.update(str(root / folder).lower() for folder in replaced)
        try:
            lines = read_text(root / "descriptor.mod").splitlines()
        except OSError:
            continue
        for line in lines:
            key, _, value = line.partition("#")[0].partition("=")
            if key.strip() == "replace_path":
                replaced.add(value.strip(' \t"/').lower())
    return lambda path: str(path.parent).lower() in hidden


def resolve_run_output(
    path: str, mod_root: Path, uploads_dir: Path | None = None, *, save: bool = False
) -> Path:
    """Resolve a log or text save inside the mod, HOI4 logs or configured uploads."""
    if not isinstance(path, str) or not Path(path).is_absolute():
        raise PathAccessError("path must be an absolute path")
    suffixes = (".hoi4",) if save else (".log", ".txt")
    if Path(path).suffix.lower() not in suffixes:
        raise PathAccessError(f"path must end in {' or '.join(suffixes)}")
    logs = Path("Paradox Interactive/Hearts of Iron IV/logs")
    roots = [mod_root, Path.home() / "Documents" / logs]
    if sys.platform.startswith("linux"):
        roots.append(Path.home() / ".local/share" / logs)
    if uploads_dir is not None:
        roots.append(uploads_dir)
    try:
        resolved = validate_user_path(path, roots, require_file=True)
    except OSError, RuntimeError, ValueError:
        kind = "Save" if save else "Log"
        raise PathAccessError(f"{kind} file not found or outside the allowed roots") from None
    if resolved.suffix.lower() not in suffixes:
        raise PathAccessError(f"resolved path must end in {' or '.join(suffixes)}")
    return resolved


def is_under_vanilla(abs_path: Path, vanilla_path: Path | None) -> bool:
    """True when `abs_path` sits inside the read-only vanilla reference tree.

    Vanilla files keep loading under the engine even when malformed in ways the
    strict parser rejects (unclosed final block, a leading `+` number), so callers
    use this to opt them into the parser's EOF recovery instead of failing reads.
    """
    return vanilla_path is not None and abs_path.is_relative_to(vanilla_path)


def resolve_scope_file(
    relpath: str,
    mod_root: Path,
    vanilla_path: Path | None,
    submod_root: Path | None = None,
) -> Path | None:
    """Locate a scope file, preferring submod, then mod, then vanilla.

    `relpath` is caller-supplied (a tool argument), so it must stay inside the
    root it resolves against: absolute paths and `..` traversal are rejected
    rather than read.
    """
    for root in roots_for(mod_root, vanilla_path, submod_root):
        p = contained(root, relpath)
        if p is not None and p.exists():
            return p
    return None


def contained(root: Path, path: str | Path) -> Path | None:
    """`root / path` (absolute `path` passes through), or None if it escapes `root`.

    Resolves symlinks and `..` before the containment check, so symlink and
    traversal escapes are caught by the same test.
    """
    try:
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = root / candidate
        candidate = candidate.resolve()
        candidate.relative_to(root.resolve())
    except ValueError, OSError, RuntimeError:
        return None
    return candidate


def validate_user_path(
    path: str | Path,
    roots: Path | list[Path],
    *,
    extensions: Collection[str] | None = None,
    require_file: bool = False,
) -> Path:
    """Resolve a user-supplied path against content roots, raising on escape.

    Relative paths resolve against the first root that contains an existing
    match, falling back to the first root; absolute paths are used as-is.
    The resolved location must land inside at least one of `roots`. With
    `require_file`, the target must be a regular file; with `extensions`, its
    suffix must be in the allowlist.

    Raises `PathAccessError` when any check fails.
    """
    root_list = [roots] if isinstance(roots, Path) else list(roots)
    first = next(r for r in root_list if r is not None)
    p = Path(path)
    if p.is_absolute():
        resolved = p.resolve()
    else:
        resolved = next(
            (c for root in root_list if (c := contained(root, p)) is not None and c.exists()),
            (first / p).resolve(),
        )

    if not any(resolved.is_relative_to(root.resolve()) for root in root_list):
        allowed = " or ".join(str(root) for root in root_list)
        raise PathAccessError(f"{path!r} is outside the allowed content roots ({allowed})")

    if require_file and not resolved.is_file():
        raise PathAccessError(f"{resolved} is not a regular file")

    if extensions is not None and resolved.suffix not in extensions:
        allowed_ext = ", ".join(sorted(extensions))
        raise PathAccessError(f"{resolved} has an unsupported extension (allowed: {allowed_ext})")

    return resolved
