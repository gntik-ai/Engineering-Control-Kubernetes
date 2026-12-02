"""How much memory the process holds, said where it can be read.

The console runs the API and its background workers in one process with a limit on its
memory; when it passes the limit it is killed, and the API answers 502 while it starts
again. What holds the memory is not otherwise seen: this reads the resident size from
the kernel and says it in the log when it moves, and after an API call that it grew by.
"""

from __future__ import annotations

import asyncio
import os
from typing import Final

import structlog

LOG = structlog.get_logger(__name__)
PAGE: Final = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
# A move smaller than this is not said: the log stays quiet while nothing happens.
MOVED_BYTES: Final = 32 * 1024 * 1024
# An API call after which the process holds this much more is named.
GREW_BYTES: Final = 24 * 1024 * 1024
# And one that took this long, whatever it held.
SLOW_SECONDS: Final = 5.0
EVERY_SECONDS: Final = 60.0
MB: Final = 1024 * 1024


def resident() -> int | None:
    """The bytes of memory the process holds now, or None where the kernel does not say."""
    try:
        with open("/proc/self/statm", encoding="ascii") as statm:
            return int(statm.read().split()[1]) * PAGE
    except (OSError, ValueError, IndexError):
        return None


def limit() -> int | None:
    """The memory the process may hold before it is killed, where a cgroup says so."""
    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            with open(path, encoding="ascii") as said:
                value = said.read().strip()
        except OSError:
            continue
        if value.isdigit() and int(value) < 1 << 60:
            return int(value)
    return None


def call(path: str, method: str, before: int | None, seconds: float, status: int) -> None:
    """Say an API call that the process grew by, or that took long."""
    after = resident()
    if before is None or after is None:
        return
    grew = after - before
    if grew >= GREW_BYTES or seconds >= SLOW_SECONDS:
        LOG.info(
            "api_memory",
            method=method,
            path=path,
            status=status,
            seconds=round(seconds, 2),
            resident_mb=after // MB,
            grew_mb=grew // MB,
        )


async def watch(process: str) -> None:
    """Say the resident size once a minute, when it moved since it was last said, and
    always the largest it has been."""
    said: int | None = None
    largest = 0
    most = limit()
    while True:
        now = resident()
        if now is not None:
            largest = max(largest, now)
            if said is None or abs(now - said) >= MOVED_BYTES:
                LOG.info(
                    "process_memory",
                    process=process,
                    resident_mb=now // MB,
                    largest_mb=largest // MB,
                    limit_mb=most // MB if most else None,
                )
                said = now
        await asyncio.sleep(EVERY_SECONDS)
