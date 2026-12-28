"""How much memory the process holds, said where it can be read.

The console runs the API and its background workers in one process with a limit on its
memory; when it passes the limit it is killed, and the API answers 502 while it starts
again. What holds the memory is not otherwise seen: this reads the resident size from
the kernel and says it in the log when it moves, and after an API call that it grew by.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Final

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


def call(
    path: str,
    method: str,
    before: int | None,
    seconds: float,
    status: int,
    *,
    waited: float = 0.0,
) -> None:
    """Say an API call that the process grew by, that took long, or that waited long
    for its turn among the heavy calls."""
    after = resident()
    if before is None or after is None:
        return
    grew = after - before
    if grew >= GREW_BYTES or seconds >= SLOW_SECONDS or waited >= SLOW_SECONDS:
        LOG.info(
            "api_memory",
            method=method,
            path=path,
            status=status,
            seconds=round(seconds, 2),
            resident_mb=after // MB,
            grew_mb=grew // MB,
            **({"waited": round(waited, 2)} if waited >= 0.5 else {}),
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


# The calls that read or change much of a project at once: what the log of the console
# showed taking seconds or growing it by tens of MB (2 December 2026). Run side by side,
# each holds its own copy of a project's plan, and together they passed the limit while
# lines of Organize were decided one after the other.
HEAVY: Final = (
    "GET /api/dashboard/projects/{name}/needs-you",
    "GET /api/dashboard/projects/{name}/reviews/waiting",
    "GET /api/dashboard/projects/{name}/replacements",
    "GET /api/dashboard/projects/{name}/planning/health",
    "GET /api/dashboard/projects/{name}/planning-reviews",
    "GET /api/dashboard/projects/{name}/organize/ground",
    "GET /api/dashboard/projects/{name}/organize/stories-issues",
    "GET /api/dashboard/projects/{name}/organize/epics-stories",
    "GET /api/dashboard/projects/{name}/reorganize/batches",
    "GET /api/dashboard/projects/{name}/coverage",
    "GET /api/dashboard/projects/{name}/signals",
    "GET /api/dashboard/projects/{name}/review-settings",
    "GET /api/dashboard/projects/{name}/model-trials",
    "GET /api/dashboard/projects/{name}/judge-trials",
    "GET /api/dashboard/projects/{name}/evidence/reviews",
    "GET /api/dashboard/projects/{name}/labels/next",
    "POST /api/dashboard/projects/{name}/organize/stories-issues/lines/{line}",
    "POST /api/dashboard/projects/{name}/organize/stories-issues/lines/{line}/undo",
    "POST /api/dashboard/projects/{name}/organize/stories-issues/groups",
    "POST /api/dashboard/projects/{name}/organize/epics-stories/lines/{line}",
    "POST /api/dashboard/projects/{name}/organize/epics-stories/lines/{line}/undo",
    "POST /api/dashboard/projects/{name}/organize/epics-stories/groups",
    "POST /api/dashboard/projects/{name}/coverage/lines/{line}",
    "POST /api/dashboard/projects/{name}/connections/{key}/lines/{line}",
    "POST /api/dashboard/projects/{name}/connections/{key}/accept-proposed",
    "POST /api/dashboard/projects/{name}/connections/{key}/findings/approve-all",
    "GET /api/dashboard/projects/{name}/replacements/{key}/plan",
    "GET /api/dashboard/projects/{name}/replacements/{key}/carrying",
    "GET /api/dashboard/projects/{name}/replacements/{key}/sorting",
)
# How many of them work at once; the others wait their turn, holding nothing.
AT_ONCE: Final = 3
# How many of those turns one project takes. Seen on 13 December 2026: the page of a small
# project, whose calls each answer in a fifth of a second, stayed grey for ten seconds
# and more, because three reads of a large project (five to sixteen seconds each) held
# every turn. One turn is always left for the others.
OF_ONE_PROJECT: Final = 2
_PROJECT: Final = re.compile(r"/api/dashboard/projects/([^/]+)/")


def _pattern(route: str) -> re.Pattern[str]:
    method, path = route.split(" ", 1)
    parts = re.split(r"(\{[a-z_]+\})", path)
    body = "".join("[^/]+" if part.startswith("{") else re.escape(part) for part in parts)
    return re.compile(f"{method} {body}")


class Lane:
    """The heavy calls of the API, a few at a time."""

    def __init__(self, routes: tuple[str, ...] = HEAVY, at_once: int | None = None) -> None:
        self.patterns = [_pattern(route) for route in routes]
        self.at_once = at_once or AT_ONCE
        self._turns: asyncio.Semaphore | None = None
        # The turns of each project that has a heavy call under way or waiting.
        self._own: dict[str, tuple[asyncio.Semaphore, int]] = {}

    def heavy(self, method: str, path: str) -> bool:
        asked = f"{method.upper()} {path.rstrip('/')}"
        return any(pattern.fullmatch(asked) for pattern in self.patterns)

    @property
    def turns(self) -> asyncio.Semaphore:
        # Made in the loop that serves the calls.
        if self._turns is None:
            self._turns = asyncio.Semaphore(self.at_once)
        return self._turns

    @contextlib.asynccontextmanager
    async def turn(self, path: str) -> AsyncIterator[None]:
        """A heavy call's turn: among the calls of its own project first, then among
        all of them. A project that asks much waits on itself, and leaves a turn to the
        others."""
        named = _PROJECT.match(path)
        if named is None:
            async with self.turns:
                yield
            return
        project = named.group(1)
        own, calls = self._own.get(project) or (
            asyncio.Semaphore(max(1, min(OF_ONE_PROJECT, self.at_once - 1))),
            0,
        )
        self._own[project] = (own, calls + 1)
        try:
            async with own, self.turns:
                yield
        finally:
            own, calls = self._own[project]
            if calls <= 1:
                # Nothing of the project is under way or waits: it is not kept.
                del self._own[project]
            else:
                self._own[project] = (own, calls - 1)


class Shared:
    """A read that is under way is worked out once: who asks for the same meanwhile gets
    its answer. On 28 December 2026 several pages asked for the inbox together, each held
    its own copy of what it is made of (100 to 170 MB), and the process passed its limit.
    Nothing is kept: who asks after the answer was given gets a new one."""

    def __init__(self) -> None:
        self._under_way: dict[str, asyncio.Task[Any]] = {}

    async def read(self, key: str, work: Callable[[], Awaitable[Any]]) -> Any:
        task = self._under_way.get(key)
        if task is None:

            async def answer() -> Any:
                return await work()

            task = asyncio.create_task(answer())
            self._under_way[key] = task
            task.add_done_callback(lambda done: self._ended(key, done))
        # A caller that goes away does not take the answer from the others.
        return await asyncio.shield(task)

    def _ended(self, key: str, task: asyncio.Task[Any]) -> None:
        if self._under_way.get(key) is task:
            del self._under_way[key]
        if not task.cancelled():
            # Seen here too, so that a failure whose callers have all gone is not
            # reported as one that nobody looked at.
            task.exception()
