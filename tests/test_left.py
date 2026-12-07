"""A pull request the platform opened is never left without a run. A run that failed
after it opened one can be taken up at the pull request at any time, also when what it had
made is gone: GitHub is read afresh there. Where the project says so the platform takes
such a run up by itself, twice at most, and then asks the administrator in the inbox."""

# Fixtures of other test modules are named as parameters.
# ruff: noqa: F811

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from engineering_control.dashboard.project_records import ProjectConflict, ProjectInvalid
from engineering_control.dashboard.schemas import TakeUpInput, WithoutAskingInput
from engineering_control.dashboard.without_asking import WithoutAsking
from engineering_control.db.models import BacklogItem, KeptVolume, ProjectRecord, SandboxRun
from engineering_control.engine.catalogue import REPAIR_ROUNDS
from engineering_control.engine.tasks import Checks
from engineering_control.sandbox import pods
from engineering_control.sandbox.runs import LEFT_TIMES
from tests.test_checks_repair import LOG, PROJECT, SHA, _check, _cloned, _published
from tests.test_sandbox_delivery import (  # noqa: F401 - ``world`` is a fixture
    _implemented,
    asks_before_merging,
    world,
)
from tests.test_take_up import STUCK

RED = [_check("build"), _check("unit tests", "failure", number=31, run=900, job=5)]
STOPPED = [_check("build"), _check("real-stack", "cancelled", number=32, run=901, job=6)]
GREEN = [_check("build"), _check("real-stack")]


@pytest.fixture(autouse=True)
def _ask_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub is asked at every pass, and what was cancelled is started again at once."""
    monkeypatch.setattr(Checks, "POLL_SECONDS", 0)
    monkeypatch.setattr(Checks, "APPEAR_SECONDS", 0)
    monkeypatch.setattr(Checks, "RERUN_SECONDS", 0)
    monkeypatch.setattr(Checks, "CANCELLED_SECONDS", 0)


async def _stuck_at_repair(world: Any) -> UUID:
    """A run that published, whose check was red, and whose repair the agent gave up."""
    hub = world.hub
    hub.check_runs = RED
    hub.logs[5] = LOG
    run = await _published(world)
    assert (run["state"], run["outcome"]) == ("running", "check_read"), run["detail"]
    await world.step("restore", _cloned(SHA))
    await world.step("reinstall", _cloned(SHA))
    await world.step("repair", _implemented("chatgpt", STUCK))
    await world.launcher.tick()
    failed = world.run(run["id"])
    assert (failed["state"], failed["outcome"]) == ("failed", "blocked"), failed["detail"]
    assert failed["data"]["pull_request"]["number"] == 77 and not hub.merged
    return UUID(run["id"])


async def _cancelled_each_time(world: Any) -> UUID:
    """A run whose pull request stands open with a check GitHub cancelled each time."""
    world.hub.check_runs = STOPPED
    run = await _published(world)
    for _ in range(2 * Checks.CANCELLED_RERUNS + 2):
        if world.run(run["id"])["state"] == "failed":
            break
        await world.launcher.tick()
    failed = world.run(run["id"])
    assert (failed["state"], failed["outcome"]) == ("failed", "checks_failed"), failed["detail"]
    return UUID(run["id"])


def _let_go(world: Any) -> None:
    with world.sessions.begin() as session:
        session.scalars(select(KeptVolume)).one().kept_until = datetime.now(UTC) - timedelta(
            minutes=1
        )
    world.launcher._volumes_looked = float("-inf")


async def _looked(world: Any) -> None:
    """A pass of the launcher in which the pull requests of failed runs are looked at."""
    world.launcher._left_looked = float("-inf")
    await world.launcher.tick()


def _follows(world: Any, on: bool = True) -> None:
    WithoutAsking(world.sessions).save(
        PROJECT, publish_unasked=False, merge_unasked=None, follow_unasked=on
    )


def _left(world: Any) -> list[dict[str, Any]]:
    return [entry for entry in world.runs.inbox() if entry["kind"] == "pull_request_left"]


# --- taken up at the pull request ------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_run_whose_repair_failed_can_go_on_at_its_pull_request_instead(
    world: Any,
) -> None:
    run_id = await _stuck_at_repair(world)
    hub = world.hub
    # Its volume is kept: it can be taken up at the step that failed, or at the task
    # that follows its pull request.
    stands = world.runs.taking_up(run_id)
    assert (stands["can"], stands["at"], stands["or_at"]) == (True, "repair", "checks")
    assert stands["at_pull_request"] is False and stands["until"] is not None
    # Nothing is added to a sandbox before a task of the platform's own.
    with pytest.raises(ProjectInvalid, match="at its pull request the run begins"):
        world.runs.take_up(
            run_id, by="administrator", at_pull_request=True, first={"browser": True}
        )
    steps = len(world.run(str(run_id))["steps"])
    taken = world.runs.take_up(run_id, by="administrator", at_pull_request=True)
    assert taken["at"] == "checks" and taken["detail"] == (
        "Taken up again at checks by the administrator."
    )
    going = world.run(str(run_id))
    assert going["data"]["at"] == "checks" and "checks" not in going["data"]
    assert len(going["steps"]) == steps, "no step is taken again"
    assert len(going["data"]["repairs"]) == 1, "the repairs it used stay counted"
    # GitHub is read afresh: somebody made the check green meanwhile, and it is merged.
    hub.check_runs = GREEN
    await world.launcher.tick()
    await world.launcher.tick()
    done = world.run(str(run_id))
    assert (done["state"], done["outcome"]) == ("succeeded", "merged"), done["detail"]
    assert hub.merged == [{"sha": SHA, "merge_method": "squash"}]
    assert world.fake.pods == {}, "no sandbox ran for it"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_run_whose_volume_is_gone_is_taken_up_at_its_pull_request(world: Any) -> None:
    run_id = await _stuck_at_repair(world)
    hub = world.hub
    _let_go(world)
    await world.launcher.tick()
    assert pods.workspace_claim(run_id) not in world.fake.claims
    # What it had made is gone and its pull request is not: it goes on there.
    stands = world.runs.taking_up(run_id)
    assert (stands["can"], stands["at"], stands["until"]) == (True, "checks", None)
    assert stands["at_pull_request"] is True and stands["or_at"] is None
    # GitHub cancelled a check meanwhile. Nothing failed: it is started again, and green.
    hub.check_runs, hub.reran = STOPPED, []
    hub.after_rerun = GREEN
    world.runs.take_up(run_id, by="administrator")
    await world.launcher.tick()
    again = world.run(str(run_id))
    assert again["state"] == "running" and hub.reran == [901]
    assert again["detail"] == (
        "GitHub had cancelled 1 of 2 checks on pull request #77: real-stack. Nothing "
        "failed; they were started again, waiting for them."
    )
    await world.launcher.tick()
    await world.launcher.tick()
    done = world.run(str(run_id))
    assert (done["state"], done["outcome"]) == ("succeeded", "merged"), done["detail"]
    assert hub.merged == [{"sha": SHA, "merge_method": "squash"}]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_run_that_opened_no_pull_request_is_taken_up_only_where_it_failed(
    world: Any,
) -> None:
    from tests.test_take_up import _failed_at_implement

    failed = await _failed_at_implement(world)
    run_id = UUID(failed["id"])
    stands = world.runs.taking_up(run_id)
    assert (stands["at"], stands["or_at"], stands["at_pull_request"]) == ("implement", None, False)
    with pytest.raises(ProjectConflict, match="opened no pull request"):
        world.runs.take_up(run_id, by="administrator", at_pull_request=True)
    assert world.run(failed["id"])["state"] == "failed"
    _let_go(world)
    await world.launcher.tick()
    assert world.runs.taking_up(run_id)["can"] is False
    await world.github.aclose()


# --- the platform takes it up by itself ------------------------------------------------------


def test_the_switch_is_off_until_it_is_said_and_stays_when_nothing_is_said(world: Any) -> None:
    settings = WithoutAsking(world.sessions)
    assert settings.of(PROJECT)["follow_unasked"] is False
    assert settings.save(PROJECT, publish_unasked=False, merge_unasked=None)["follow_unasked"] is (
        False
    )
    _follows(world)
    assert settings.of(PROJECT)["follow_unasked"] is True
    # Saved without a word of it, as the console did before there was this switch.
    kept = settings.save(PROJECT, publish_unasked=True, merge_unasked=True)
    assert kept["follow_unasked"] is True and kept["publish_unasked"] is True
    _follows(world, False)
    assert settings.of(PROJECT)["follow_unasked"] is False
    # What the console sends: unsaid where an older page does not know it.
    token = "t" * 32
    said = WithoutAskingInput(csrf_token=token, current_password="p" * 12, publish_unasked=False)
    assert said.follow_unasked is None
    assert TakeUpInput(csrf_token=token).at_pull_request is False


@pytest.mark.asyncio
async def test_the_platform_takes_such_a_run_up_twice_and_then_asks(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Checks, "CANCELLED_RERUNS", 1)
    asks_before_merging(world)
    run_id = await _cancelled_each_time(world)
    hub = world.hub
    # The project does not say so: nothing is taken up, and nobody is asked.
    assert world.runs.left_behind() == []
    await _looked(world)
    assert world.run(str(run_id))["state"] == "failed" and _left(world) == []

    _follows(world)
    [left] = world.runs.left_behind()
    assert (left["run_id"], left["number"], left["sha"]) == (run_id, 77, SHA)
    assert (left["repairs"], left["times"], left["merged"]) == (0, 0, False)
    for times in range(1, LEFT_TIMES + 1):
        hub.reran = []
        await _looked(world)
        taken = world.run(str(run_id))
        assert taken["state"] == "running" and taken["data"]["taken_up"] == times
        assert taken["data"]["left"] == {
            "state": "cancelled",
            "asks": False,
            "times": times,
            "said": "Taken up by the platform, because GitHub cancelled 1 checks of pull "
            "request #77, and nothing failed.",
        }
        # GitHub is read afresh: what was cancelled is started again, as for any run.
        assert hub.reran == [901] and _left(world) == []
        # Not looked at again while it runs, and not before ten minutes have passed.
        await world.launcher.tick()
        failed = world.run(str(run_id))
        assert (failed["state"], failed["outcome"]) == ("failed", "checks_failed")
        await world.launcher.tick()
        assert world.run(str(run_id))["state"] == "failed"

    # Twice by itself, and it failed again: the administrator is asked, once.
    await _looked(world)
    asked = world.run(str(run_id))
    assert asked["state"] == "failed" and asked["data"]["taken_up"] == LEFT_TIMES
    [entry] = _left(world)
    assert (entry["run_id"], entry["pull_request"], entry["project"]) == (str(run_id), 77, PROJECT)
    assert entry["since"] and entry["detail"].startswith(
        "Pull request #77 is open and no run follows it. The platform took the run up 2 "
        "times by itself, and it failed again: GitHub cancelled 1 of 2 checks on pull "
        "request #77: real-stack."
    )
    await _looked(world)
    assert [again["since"] for again in _left(world)] == [entry["since"]]
    assert world.run(str(run_id))["data"]["taken_up"] == LEFT_TIMES

    # The administrator takes it up: the entry goes, and the platform counts anew.
    hub.check_runs = GREEN
    world.runs.take_up(run_id, by="administrator")
    assert _left(world) == [] and "left" not in world.run(str(run_id))["data"]
    await world.launcher.tick()
    waits = world.run(str(run_id))
    assert (waits["state"], waits["outcome"]) == ("waiting", "checks_passed"), waits["detail"]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_what_the_platform_finds_decides_whether_it_takes_the_run_up(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Checks, "CANCELLED_RERUNS", 1)
    asks_before_merging(world)
    run_id = await _cancelled_each_time(world)
    hub = world.hub
    _follows(world)

    def left() -> dict[str, Any]:
        found: dict[str, Any] = world.run(str(run_id))["data"].get("left") or {}
        return found

    def forget() -> None:
        with world.sessions.begin() as session:
            run = session.get_one(SandboxRun, run_id)
            run.data = {key: value for key, value in run.data.items() if key != "left"}

    # A paused project starts nothing.
    with world.sessions.begin() as session:
        session.query(ProjectRecord).filter_by(name=PROJECT).one().paused_at = datetime.now(UTC)
    assert world.runs.left_behind() == []
    with world.sessions.begin() as session:
        session.query(ProjectRecord).filter_by(name=PROJECT).one().paused_at = None

    # Its branch was moved by somebody: the run cannot go on with it, and says so.
    hub.pull_head = "1" * 40
    await _looked(world)
    assert world.run(str(run_id))["state"] == "failed"
    assert (left()["state"], left()["asks"]) == ("moved", True)
    assert left()["said"] == (
        "Pull request #77 is open and no run follows it. Its branch was moved on GitHub "
        f"to {'1' * 12} since the run published {SHA[:12]}, so the run cannot go on with it."
    )
    assert [entry["detail"] for entry in _left(world)] == [left()["said"]]
    hub.pull_head = SHA
    forget()

    # Red, and the run has used its repairs: asked, not taken up.
    hub.check_runs = RED
    world.runs.merge_data(run_id, {"repairs": [{"sha": SHA, "jobs": ["unit tests"]}] * 3})
    assert REPAIR_ROUNDS == 3
    await _looked(world)
    assert world.run(str(run_id))["state"] == "failed"
    assert (left()["state"], left()["asks"]) == ("red", True)
    assert left()["said"] == (
        "Pull request #77 is open and no run follows it. 1 of its checks are red (unit "
        "tests), and the run has used its 3 repairs."
    )
    forget()

    # The work went on in a later run of the same item: that one is followed.
    with world.sessions.begin() as session:
        earlier = session.get_one(SandboxRun, run_id)
        session.add(
            SandboxRun(
                kind=earlier.kind,
                state="succeeded",
                title=earlier.title,
                project_id=earlier.project_id,
                item_id=earlier.item_id,
                data={},
                created_at=earlier.created_at + timedelta(hours=1),
            )
        )
    assert world.runs.left_behind() == []
    with world.sessions.begin() as session:
        later = session.scalars(select(SandboxRun).where(SandboxRun.state == "succeeded")).one()
        session.delete(later)
    assert len(world.runs.left_behind()) == 1

    # The platform cannot take it up: the administrator is asked, with why.
    hub.check_runs = STOPPED

    def refused(*_given: Any, **_said: Any) -> None:
        raise ProjectConflict("the time its flow allows is used up")

    with monkeypatch.context() as patched:
        patched.setattr(world.runs, "take_up", refused)
        await _looked(world)
    assert world.run(str(run_id))["state"] == "failed"
    assert (left()["state"], left()["asks"]) == ("cancelled", True)
    assert left()["said"] == (
        "Pull request #77 is open and no run follows it. The platform could not take the "
        "run up: the time its flow allows is used up"
    )
    forget()

    # Closed without being merged: said once, and not looked at again.
    hub.pull_state = {"state": "closed"}
    await _looked(world)
    assert left() == {
        "state": "closed",
        "asks": False,
        "said": "Pull request #77 was closed on GitHub without being merged.",
    }
    assert world.runs.left_behind() == [] and _left(world) == []
    assert world.run(str(run_id))["state"] == "failed"
    with world.sessions() as session:
        assert session.get_one(BacklogItem, world.item_id) is not None
    await world.github.aclose()
