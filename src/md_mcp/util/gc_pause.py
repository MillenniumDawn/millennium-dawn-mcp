"""Pause the cyclic garbage collector while building objects that have no cycles."""

from __future__ import annotations

import gc
import threading
from collections.abc import Iterator
from contextlib import contextmanager

_lock = threading.Lock()
_pauses = 0
_was_enabled = False


@contextmanager
def gc_paused() -> Iterator[None]:
    """Hold off the cyclic garbage collector while many acyclic objects are built.

    Parsed trees and index records have no reference cycles, so a collection in
    the middle frees nothing but still walks every object built so far. Pauses
    nest and overlap across threads, so only the last one to finish turns the
    collector back on.
    """
    global _pauses, _was_enabled
    with _lock:
        if _pauses == 0:
            _was_enabled = gc.isenabled()
            gc.disable()
        _pauses += 1
    try:
        yield
    finally:
        with _lock:
            _pauses -= 1
            if _pauses == 0 and _was_enabled:
                gc.enable()
