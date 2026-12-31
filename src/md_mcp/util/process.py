"""Run a child process and take its whole process tree down on timeout.

Mod scripts and validators fork ``multiprocessing`` pools. ``subprocess.run``
kills only the direct child on timeout, which leaves the pool workers running at
full CPU. The child gets ``stdin=DEVNULL``, or a pipe carrying ``input``, so it
can never read the server's JSON-RPC stream.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
from pathlib import Path
from typing import Mapping, Optional

_SOURCE_ROOT = str(Path(__file__).resolve().parents[2])


def package_env() -> dict[str, str]:
    """This environment with this ``md_mcp`` copy first on ``PYTHONPATH``.

    A child that imports ``md_mcp`` then gets the copy the server runs, not
    whichever one is installed for ``sys.executable``.
    """
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        value for value in (_SOURCE_ROOT, env.get("PYTHONPATH", "")) if value
    )
    return env


def run_in_group(
    cmd: list[str],
    *,
    timeout: float,
    cwd: Optional[str] = None,
    text: bool = False,
    env: Optional[Mapping[str, str]] = None,
    input: Optional[str] = None,
) -> subprocess.CompletedProcess:
    """``subprocess.run(capture_output=True)`` that kills the child's process group on timeout.

    Raises ``subprocess.TimeoutExpired`` like ``subprocess.run``. Windows uses
    ``taskkill /T /F`` to terminate the process tree.

    Every child is a Python script, so it runs in UTF-8 mode and ``text`` is UTF-8
    here too. Windows would otherwise use the system code page, which cannot hold
    most of the mod's text.
    """
    with subprocess.Popen(
        cmd,
        cwd=cwd,
        stdin=subprocess.DEVNULL if input is None else subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        encoding="utf-8" if text else None,
        errors="replace" if text else None,
        env={**(os.environ if env is None else env), "PYTHONUTF8": "1"},
        start_new_session=True,
    ) as proc:
        try:
            stdout, stderr = proc.communicate(input, timeout=timeout)
        except subprocess.TimeoutExpired:
            if hasattr(os, "killpg"):
                with contextlib.suppress(OSError):
                    os.killpg(proc.pid, signal.SIGKILL)
            else:
                if os.name == "nt":
                    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                        subprocess.run(
                            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=10,
                            check=False,
                        )
                with contextlib.suppress(OSError):
                    proc.kill()
            proc.wait()
            raise
    return subprocess.CompletedProcess(proc.args, proc.returncode, stdout, stderr)
