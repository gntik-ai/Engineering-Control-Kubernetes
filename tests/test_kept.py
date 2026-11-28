"""What takes long to work out is worked out by one request at a time: the others wait
for it, or take what was known before, and none works it out again for itself. On 28
November 2026 they all did, each holding a database connection, and the console had
none left."""

import threading
import time
from pathlib import Path
from typing import Any

from engineering_control.dashboard import coverage
from engineering_control.dashboard.kept import once
from tests.test_automatic_planning import post
from tests.test_coverage import documents, shown
from tests.test_dashboard_web import _authenticated_client
from tests.test_needs_you import SAVE
from tests.test_review_settings import ready


def together(count: int, call: Any) -> list[Any]:
    """The same call from several threads at once, and what each got."""
    got: list[Any] = [None] * count
    gate = threading.Barrier(count)

    def one(place: int) -> None:
        gate.wait()
        got[place] = call()

    threads = [threading.Thread(target=one, args=(place,)) for place in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)
    return got


def test_several_at_once_work_it_out_once_and_the_rest_wait() -> None:
    store: dict[str, tuple[float, Any, int]] = {}
    worked: list[str] = []

    def slow(value: int) -> Any:
        def work() -> int:
            worked.append("once")
            time.sleep(0.2)
            return value

        return work

    # Nothing is known yet: one works it out, and the others wait for it and take it.
    assert together(8, lambda: once(store, "p", "mark 1", 300.0, slow(1))) == [1] * 8
    assert len(worked) == 1
    # Kept: nobody works.
    assert once(store, "p", "mark 1", 300.0, slow(9)) == 1 and len(worked) == 1
    # It changed: one works the new out, and whoever comes meanwhile waits for it.
    assert together(8, lambda: once(store, "p", "mark 2", 300.0, slow(2))) == [2] * 8
    assert len(worked) == 2
    # Another key is another thing, and what is too old is worked out again.
    assert once(store, "q", "mark 2", 300.0, slow(5)) == 5
    assert once(store, "p", "mark 2", 0.0, slow(3)) == 3 and len(worked) == 4


def test_where_a_result_behind_does_no_harm_nobody_waits() -> None:
    store: dict[str, tuple[float, Any, int]] = {}
    started, release = threading.Event(), threading.Event()
    worked: list[int] = []

    def work() -> int:
        worked.append(1)
        started.set()
        release.wait(timeout=10)
        return 2

    assert once(store, "p", "mark 1", 300.0, lambda: 1, behind=True) == 1
    # It changed. One request works the new out, slowly.
    first = threading.Thread(target=lambda: once(store, "p", "mark 2", 300.0, work, behind=True))
    first.start()
    assert started.wait(timeout=10)
    # Those that arrive meanwhile take what was known, at once, and work nothing out.
    began = time.monotonic()
    assert [once(store, "p", "mark 2", 300.0, work, behind=True) for _ in range(20)] == [1] * 20
    assert time.monotonic() - began < 1.0 and len(worked) == 1
    release.set()
    first.join(timeout=10)
    # Then the new is known to all.
    assert once(store, "p", "mark 2", 300.0, work, behind=True) == 2 and len(worked) == 1
    # A failure is not kept: the next request works it out.
    try:
        once(store, "p", "mark 3", 300.0, lambda: 1 // 0, behind=True)
    except ZeroDivisionError:
        pass
    assert once(store, "p", "mark 3", 300.0, lambda: 7, behind=True) == 7


def test_the_coverage_page_read_by_many_at_once_reads_the_parts_once(
    tmp_path: Path, monkeypatch: Any
) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        ready(repo, monkeypatch)
        documents(repo)
        assert post(client, "review-settings", **SAVE).status_code == 200
        # Parts are kept only once a run has read them: until then nothing is weighed.
        assert shown(client)["can_start"]
        assert post(client, "coverage/runs").status_code == 200
        repo.coverage.tick()
        weighed: list[int] = []
        real = coverage.CoverageRun._weigh

        def slow(db: Any, project: Any) -> dict[str, Any]:
            weighed.append(1)
            time.sleep(0.3)
            return real(db, project)

        monkeypatch.setattr(coverage.CoverageRun, "_weigh", staticmethod(slow))
        coverage._PLANS.clear()
        pages = together(6, lambda: repo.coverage.shown("falcone"))
        assert all(page is not None and "plan" in page for page in pages)
        assert len({page["plan"]["to_ask"] for page in pages}) == 1
        assert len(weighed) == 1, "six readers at once, and the parts were read once"
    finally:
        client.close()
