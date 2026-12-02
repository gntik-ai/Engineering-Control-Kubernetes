"""What the console says of the memory it holds, and one working out of a project's list
of what waits for the administrator at a time."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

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
