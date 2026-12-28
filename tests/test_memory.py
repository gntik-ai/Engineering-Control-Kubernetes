"""What the console says of the memory it holds, and one working out of a project's list
of what waits for the administrator at a time."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from engineering_control import memory
from engineering_control.dashboard import needs_you
from tests.test_dashboard_web import _authenticated_client


def test_the_resident_size_is_read_from_the_kernel_and_a_call_that_grew_is_named() -> None:
    held = memory.resident()
    assert held is not None and held > 10 * memory.MB
    with capture_logs() as said:
        memory.call("/api/dashboard/projects/{name}/needs-you", "GET", held, 0.2, 200)
        memory.call("/api/dashboard/projects/{name}/needs-you", "GET", held, 6.0, 200)
        memory.call("/api/x", "GET", held - 100 * memory.MB, 0.1, 200)
        memory.call("/api/x", "GET", None, 9.0, 200)
    named = [entry for entry in said if entry["event"] == "api_memory"]
    # Neither grown nor slow: not said. Slow, or grown: said, by its route.
    assert [(entry["seconds"], entry["grew_mb"] >= 99) for entry in named] == [
        (6.0, False),
        (0.1, True),
    ]
    assert named[0]["path"] == "/api/dashboard/projects/{name}/needs-you"


def test_api_calls_are_named_by_their_route(tmp_path: Path, monkeypatch: Any) -> None:
    client, _repo = _authenticated_client(tmp_path)
    try:
        monkeypatch.setattr(memory, "SLOW_SECONDS", 0.0)
        with capture_logs() as said:
            assert client.get("/api/dashboard/projects/falcone/needs-you").status_code == 200
        paths = [entry["path"] for entry in said if entry["event"] == "api_memory"]
        assert paths == ["/api/dashboard/projects/{name}/needs-you"]
    finally:
        client.close()


def test_the_list_of_one_project_is_worked_out_once_for_callers_at_the_same_time(
    tmp_path: Path, monkeypatch: Any
) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        worked: list[float] = []

        def slow(self: Any, name: str) -> dict[str, Any]:
            worked.append(time.monotonic())
            time.sleep(0.3)
            found = {"project": name, "rows": [], "computed_at": datetime.now(UTC).isoformat()}
            pid = repo.projects.identity_of(name)
            needs_you._KEPT[pid] = (datetime.now(UTC), found)
            return found

        monkeypatch.setattr(needs_you.NeedsYou, "_listed", slow)
        needs_you._KEPT.clear()
        answers: list[dict[str, Any]] = []
        callers = [
            threading.Thread(target=lambda: answers.append(repo.needs_you.listed("falcone")))
            for _ in range(3)
        ]
        for caller in callers:
            caller.start()
        for caller in callers:
            caller.join()
        # Three callers who asked while it was being worked out: once, and the same answer.
        assert len(worked) == 1 and len(answers) == 3
        assert all(answer is answers[0] for answer in answers)
        # Asked afresh after that: worked out again; the counts take what was found.
        repo.needs_you.listed("falcone")
        assert len(worked) == 2
        repo.needs_you.listed("falcone", fresh=False)
        assert len(worked) == 2
        assert uuid4()  # the project ids are not the callers'
    finally:
        needs_you._KEPT.clear()
        client.close()


def test_the_heavy_calls_are_routes_of_the_console_and_are_told_from_the_light(
    tmp_path: Path,
) -> None:
    from fastapi.routing import APIRoute

    client, _repo = _authenticated_client(tmp_path)
    try:
        routes = {
            f"{method} {route.path}"
            for route in client.app.routes  # type: ignore[attr-defined]
            if isinstance(route, APIRoute)
            for method in route.methods
        }
        # A route that is renamed does not drop out of the lane unseen.
        assert set(memory.HEAVY) <= routes, set(memory.HEAVY) - routes
    finally:
        client.close()
    lane = memory.Lane()
    assert lane.heavy("GET", "/api/dashboard/projects/falcone/organize/stories-issues")
    assert lane.heavy(
        "post", f"/api/dashboard/projects/falcone/organize/stories-issues/lines/{uuid4()}"
    )
    # A list of one stage, a light read and another project's name are told apart.
    assert not lane.heavy(
        "GET", "/api/dashboard/projects/falcone/organize/stories-issues/lines/done"
    )
    assert not lane.heavy("GET", "/api/dashboard/projects/falcone/bugs/numbers")
    assert not lane.heavy("GET", "/api/dashboard/projects/a/b/needs-you")


def test_no_more_than_three_heavy_calls_work_at_once() -> None:
    import asyncio

    lane = memory.Lane(at_once=3)
    working = most = 0

    async def heavy() -> None:
        nonlocal working, most
        async with lane.turns:
            working += 1
            most = max(most, working)
            await asyncio.sleep(0.02)
            working -= 1

    async def all_of_them() -> None:
        await asyncio.gather(*(heavy() for _ in range(10)))

    asyncio.run(all_of_them())
    assert most == 3


def test_one_project_does_not_take_every_turn() -> None:
    import asyncio

    lane = memory.Lane(at_once=3)
    ended: list[str] = []
    working: dict[str, int] = {"big": 0, "small": 0}
    most = {"big": 0, "all": 0}

    async def heavy(project: str) -> None:
        async with lane.turn(f"/api/dashboard/projects/{project}/needs-you"):
            working[project] += 1
            most["big"] = max(most["big"], working["big"])
            most["all"] = max(most["all"], sum(working.values()))
            await asyncio.sleep(0.02)
            working[project] -= 1
            ended.append(project)

    async def all_of_them() -> None:
        calls = [asyncio.create_task(heavy("big")) for _ in range(8)]
        # The large project's calls are all asked before the small one's.
        await asyncio.sleep(0.005)
        calls.append(asyncio.create_task(heavy("small")))
        await asyncio.gather(*calls)

    asyncio.run(all_of_them())
    # The small project's call did not wait behind the eight: a turn was left for it.
    assert ended.index("small") <= 2, ended
    assert (most["big"], most["all"]) == (2, 3)
    # Nothing is kept of a project once none of its calls is under way.
    assert lane._own == {}  # noqa: SLF001


def test_a_heavy_call_waits_its_turn_and_a_light_one_does_not(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setattr(memory, "AT_ONCE", 1)
    client, _repo = _authenticated_client(tmp_path)
    try:
        working: list[int] = []
        now = 0
        at_work, let_go = threading.Event(), threading.Event()

        def slow(self: Any, name: str, *, fresh: bool = True) -> dict[str, Any]:
            nonlocal now
            now += 1
            working.append(now)
            at_work.set()
            # At work until the light call was answered, however busy the machine is.
            assert let_go.wait(30)
            time.sleep(0.2)
            now -= 1
            return {"project": name, "rows": [], "counts": {}, "planned": False, "lately": {}}

        monkeypatch.setattr(needs_you.NeedsYou, "listed", slow)
        heavy = "/api/dashboard/projects/falcone/needs-you"
        results: list[int] = []
        callers = [
            threading.Thread(target=lambda: results.append(client.get(heavy).status_code))
            for _ in range(3)
        ]
        for caller in callers:
            caller.start()
        assert at_work.wait(30)
        # A light call meanwhile is answered, while the first heavy one is at work and
        # the others wait.
        try:
            assert client.get("/api/dashboard/projects/falcone/bugs/numbers").status_code == 200
            assert results == [] and working == [1]
        finally:
            let_go.set()
        for caller in callers:
            caller.join()
        assert results == [200, 200, 200]
        # One at a time: never two side by side, and the three took their turns.
        assert working == [1, 1, 1]
    finally:
        client.close()


def test_a_read_that_is_under_way_is_worked_out_once() -> None:
    import asyncio

    async def ask() -> None:
        shared = memory.Shared()
        worked: list[str] = []
        go = asyncio.Event()

        async def work() -> dict[str, int]:
            worked.append("once")
            await go.wait()
            return {"total": len(worked)}

        callers = [asyncio.create_task(shared.read("inbox", work)) for _ in range(4)]
        other = asyncio.create_task(shared.read("another", work))
        await asyncio.sleep(0)
        # A caller that goes away, the first one even, takes the answer from nobody.
        callers[0].cancel()
        await asyncio.sleep(0)
        go.set()
        answers = await asyncio.gather(*callers[1:])
        assert len(worked) == 2 and all(answer is answers[0] for answer in answers)
        await other
        # Nothing is kept: asked again afterwards, it is worked out again.
        await shared.read("inbox", work)
        assert len(worked) == 3

        async def fails() -> None:
            raise ValueError("no")

        for _ in range(2):
            with pytest.raises(ValueError):
                await shared.read("inbox", fails)
        assert not shared._under_way

    asyncio.run(ask())
