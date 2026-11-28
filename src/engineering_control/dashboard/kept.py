"""What takes long to work out is worked out by one request at a time.

Several pages keep a result until what it was worked out from changes: a ``mark`` read
cheaply says whether it did. When it did, every request that arrived worked the result
out again, each for itself and each holding a database connection while it did. A few
changes in a row, with the page reading again after each, were enough to use up every
connection the console has, and the console then answered nothing for half a minute.

Here one request works it out. The others either wait for that one and take its result,
or, where a result that is one change behind does no harm, take what was known before
and do not wait at all.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

_GUARD = threading.Lock()
_LOCKS: dict[tuple[int, str], threading.Lock] = {}


def once[T](
    store: dict[str, tuple[float, Any, T]],
    key: str,
    mark: Any,
    fresh: float,
    work: Callable[[], T],
    *,
    behind: bool = False,
) -> T:
    """The result kept under ``key`` for this ``mark``, worked out when it is not there
    or older than ``fresh`` seconds. While one request works it out, another waits for
    it; with ``behind``, another takes what was kept before, if anything was."""
    held = store.get(key)
    if held is not None and held[1] == mark and time.monotonic() - held[0] < fresh:
        return held[2]
    with _GUARD:
        lock = _LOCKS.setdefault((id(store), key), threading.Lock())
    if behind and held is not None:
        if not lock.acquire(blocking=False):
            return held[2]
    else:
        lock.acquire()
    try:
        # Another request may have worked it out while this one waited.
        again = store.get(key)
        if again is not None and again[1] == mark and time.monotonic() - again[0] < fresh:
            return again[2]
        found = work()
        store[key] = (time.monotonic(), mark, found)
        return found
    finally:
        lock.release()
