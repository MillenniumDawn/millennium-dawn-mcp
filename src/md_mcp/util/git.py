"""The one way the server runs `git`: bounded, in bytes, with stdin closed.

Git writes paths and blobs as bytes, so callers decode stdout themselves. The
child gets ``stdin=DEVNULL``, or a pipe carrying ``input``, so it can never read
the server's JSON-RPC stream.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from subprocess import DEVNULL, SubprocessError, TimeoutExpired
from typing import Any, Optional, Sequence


class GitError(RuntimeError):
    """`git` could not start, timed out, or exited nonzero.

    `exit_code` is set only for a nonzero exit. Otherwise `__cause__` is the
    exception `subprocess.run` raised.
    """

    def __init__(
        self,
        reason: str,
        command: Sequence[str],
        *,
        exit_code: Optional[int] = None,
        stdout: object = b"",
        stderr: object = b"",
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.command = list(command)
        self.exit_code = exit_code
        self.stdout = stdout
        self.stderr = stderr

    @property
    def detail(self) -> str:
        """Git's own message: stderr, or stdout when stderr is empty."""
        return _text(self.stderr).strip() or _text(self.stdout).strip()


def _text(value: object) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value or "")


def run_git(
    args: Sequence[str], *, cwd: Path, timeout: float, input: Optional[bytes] = None
) -> bytes:
    """Run `git <args>` in `cwd` and return its stdout bytes, or raise `GitError`."""
    command = ["git", *args]
    stdin: dict[str, Any] = {"stdin": DEVNULL} if input is None else {"input": input}
    try:
        proc = subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            timeout=timeout,
            check=False,
            **stdin,
        )
    except TimeoutExpired as exc:
        raise GitError(
            f"Git command timed out after {timeout:g}s", command, stderr=exc.stderr
        ) from exc
    except (OSError, SubprocessError, ValueError) as exc:
        raise GitError(f"Could not run Git command: {exc}", command) from exc
    if proc.returncode != 0:
        raise GitError(
            f"Git exited with status {proc.returncode}",
            command,
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
        )
    return proc.stdout


def read_blobs(specs: Sequence[str], *, cwd: Path, timeout: float) -> dict[str, Optional[bytes]]:
    """Read many `<rev>:<path>` blobs with one `git cat-file --batch`.

    A spec that names no file maps to None. Raises `GitError` when git fails.
    """
    blobs: dict[str, Optional[bytes]] = dict.fromkeys(specs)
    asked = [spec for spec in blobs if "\0" not in spec]
    if not asked:
        return blobs
    # Only require Git's newer NUL framing for paths the line protocol cannot carry.
    args = ["cat-file", "--batch"]
    separator = b"\n"
    if any("\n" in spec for spec in asked):
        args.append("-Z")
        separator = b"\0"
    request = b"".join(spec.encode("utf-8", "surrogateescape") + separator for spec in asked)
    out = run_git(args, cwd=cwd, timeout=timeout, input=request)
    pos = 0
    for spec in asked:
        end = out.find(separator, pos)
        if end < 0:
            raise GitError("Git returned fewer objects than requested", ["git", "cat-file"])
        # `<oid> <type> <size>`, or `<spec> missing` with no content after it.
        header = out[pos:end].rsplit(b" ", 2)
        pos = end + 1
        if len(header) != 3 or not header[2].isdigit():
            continue
        size = int(header[2])
        if header[1] == b"blob":
            blobs[spec] = out[pos : pos + size]
        pos += size + 1
    return blobs
