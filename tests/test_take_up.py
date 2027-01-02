"""A run that failed is taken up again where it failed, with what it had made; a project
keeps what its runs were given; an agent that left tests out for want of something is
seen; and a run that still waits for the administrator is told again."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from engineering_control.chat.channel import STILL_WAITS, ChatChannel, reminders_due
from engineering_control.dashboard.project_records import ProjectConflict, ProjectInvalid
from engineering_control.dashboard.sandbox_additions import SandboxAdditions
from engineering_control.db.models import (
    KeptVolume,
    ProjectRecord,
    RunAmendment,
    RunEvent,
    SandboxRun,
    SandboxStep,
    WorkQueue,
    WorkQueueEntry,
)
from engineering_control.engine import provide
from engineering_control.sandbox import pods
from engineering_control.sandbox.queues import Budgets, Queues
from engineering_control.sandbox.runs import commands_of_project, pause_of
from engineering_control.supervisor.service import toolbox_from
from tests.test_chat import ADMINISTRATOR, FakeTransport
from tests.test_provide import ADDED, NO_BROWSER
from tests.test_run_amendments import _pod
from tests.test_sandbox_delivery import (  # noqa: F401 - ``world`` is a fixture
    _implemented,
    _log,
    _prepared,
    _ran,
    _reviewed,
    world,
)

STUCK = {
    "decision": "BLOCKED",
    "summary": "The issue names a file that is not in the repository.",
    "tests": [],
    "blocked_reason": "src/sessions.ts does not exist; the issue may mean src/session.ts.",
}
LEFT_OUT = {
    "decision": "COMPLETE",
    "summary": "Fixed the cookie check. The browser tests were skipped: Chromium is not "
    "installed in this sandbox, so CI runs them.",
    "tests": [
        {"command": "npm test", "status": "PASS", "details": "41 passed"},
        {"command": "npx playwright test", "status": "SKIPPED", "details": "no browser"},
    ],
    "blocked_reason": "",
}


async def _failed_at_implement(world: Any) -> dict[str, Any]:  # noqa: F811
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.step("prepare", _prepared())
    await world.step("implement", _implemented("chatgpt", STUCK))
    await world.launcher.tick()
    failed: dict[str, Any] = world.run(run["id"])
    assert (failed["state"], failed["outcome"]) == ("failed", "blocked"), failed["detail"]
    return failed


# --- the time a run waits for the administrator ---------------------------------------------


@pytest.mark.asyncio
async def test_the_time_a_run_waits_for_the_administrator_is_not_time_under_way(
    world: Any,  # noqa: F811
) -> None:
    from engineering_control.db.models import RunEvent

    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run_id = UUID(world.runs.start_delivery(world.item_id, toolchain=world.toolchain)["id"])
    await world.step("prepare", _prepared())

    def happened_ago(kind: str, **ago: int) -> None:
        with world.sessions.begin() as session:
            event = session.scalars(
                select(RunEvent)
                .where(RunEvent.run_id == run_id, RunEvent.kind == kind)
                .order_by(RunEvent.created_at.desc())
            ).first()
            assert event is not None
            event.created_at = datetime.now(UTC) - timedelta(**ago)

    # Under way for sixteen hours, fourteen of them waiting for a word: two count, and
    # go on counting two while it waits.
    with world.sessions.begin() as session:
        run = session.get(SandboxRun, run_id)
        run.started_at = datetime.now(UTC) - timedelta(hours=16)
    assert world.runs.minutes_running(run_id) in (959, 960)
    world.runs.run_waiting(run_id, outcome="change_ready", detail="A change waits.")
    world.runs.run_waiting(run_id, outcome="change_ready", detail="A change still waits.")
    happened_ago("waits", hours=14)
    assert world.runs.minutes_running(run_id) in (119, 120)
    # Decided two hours ago: those two hours count again, and the wait stays out.
    world.runs.decide(run_id, "publish")
    happened_ago("decided", hours=2)
    assert world.runs.minutes_running(run_id) in (239, 240)
    # A second wait, for an hour now, is left out as the first was.
    world.runs.run_waiting(run_id, outcome="checks_passed", detail="Its checks passed.")
    assert world.runs.minutes_running(run_id) in (239, 240)
    with world.sessions.begin() as session:
        newest = session.scalars(
            select(RunEvent)
            .where(RunEvent.run_id == run_id, RunEvent.kind == "waits")
            .order_by(RunEvent.created_at.desc())
        ).first()
        assert newest is not None and newest.outcome == "checks_passed"
        newest.created_at = datetime.now(UTC) - timedelta(hours=1)
    assert world.runs.minutes_running(run_id) in (179, 180)


@pytest.mark.asyncio
async def test_the_time_a_run_waits_for_something_outside_is_not_time_under_way(
    world: Any,  # noqa: F811
) -> None:
    from engineering_control.db.models import RunEvent

    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run_id = UUID(world.runs.start_delivery(world.item_id, toolchain=world.toolchain)["id"])
    await world.step("prepare", _prepared())

    def newest(kind: str, **ago: int) -> None:
        with world.sessions.begin() as session:
            event = session.scalars(
                select(RunEvent)
                .where(RunEvent.run_id == run_id, RunEvent.kind == kind)
                .order_by(RunEvent.created_at.desc(), RunEvent.id.desc())
            ).first()
            assert event is not None
            event.created_at = datetime.now(UTC) - timedelta(**ago)

    # Under way for ten hours. For the last seven it waits for its pull request's
    # checks and then for Argo CD: three hours count, and go on counting three.
    newest("began", hours=10)
    with world.sessions.begin() as session:
        run = session.get(SandboxRun, run_id)
        run.started_at = datetime.now(UTC) - timedelta(hours=10)
    assert world.runs.minutes_running(run_id) in (599, 600)
    world.runs.run_progress(run_id, outcome="checking", detail="2 of 4 checks are running.")
    newest("progress", hours=7)
    world.runs.run_progress(run_id, outcome="checking", detail="3 of 4 checks are running.")
    assert world.runs.minutes_running(run_id) in (179, 180)
    world.runs.run_progress(run_id, outcome="deploying", detail="Argo CD synchronizes it.")
    newest("progress", hours=2)
    assert world.runs.minutes_running(run_id) in (179, 180)
    # A step that began an hour ago ends the wait: that hour counts again.
    with world.sessions.begin() as session:
        session.add(RunEvent(run_id=run_id, kind="began", step="staging", position=2))
    newest("began", hours=1)
    assert world.runs.minutes_running(run_id) in (239, 240)
    # A wait that is under way now is left out as it goes.
    world.runs.run_progress(run_id, outcome="deploying", detail="Argo CD synchronizes it.")
    newest("progress", minutes=30)
    assert world.runs.minutes_running(run_id) in (209, 210)


@pytest.mark.asyncio
async def test_the_time_a_run_is_held_between_its_steps_is_not_time_under_way(
    world: Any,  # noqa: F811
) -> None:
    from engineering_control.db.models import RunEvent

    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run_id = UUID(world.runs.start_delivery(world.item_id, toolchain=world.toolchain)["id"])
    await world.step("prepare", _prepared())

    def newest(kind: str, **ago: int) -> None:
        with world.sessions.begin() as session:
            event = session.scalars(
                select(RunEvent)
                .where(RunEvent.run_id == run_id, RunEvent.kind == kind)
                .order_by(RunEvent.created_at.desc(), RunEvent.id.desc())
            ).first()
            assert event is not None
            event.created_at = datetime.now(UTC) - timedelta(**ago)

    # Under way for twelve hours. It was paused eleven hours ago, while a step was at
    # work: the step went on for another hour, and that hour counts. The ten hours
    # after it do not, nor does what is still to come of the pause; nor does the half
    # hour the step waited for its turn before it began.
    with world.sessions.begin() as session:
        run = session.get(SandboxRun, run_id)
        run.started_at = datetime.now(UTC) - timedelta(hours=12)
        for event in session.scalars(select(RunEvent).where(RunEvent.run_id == run_id)):
            event.created_at = datetime.now(UTC) - timedelta(hours=12)
        session.add(RunEvent(run_id=run_id, kind="began", step="implement", position=2))
    newest("began", minutes=11 * 60 + 30)
    world.runs.pause(run_id, why="It waits for another change.", by="administrator")
    newest("paused", hours=11)
    assert world.runs.minutes_running(run_id) in (689, 690)
    with world.sessions.begin() as session:
        session.add(RunEvent(run_id=run_id, kind="ended", step="implement", position=2))
    newest("ended", hours=10)
    assert world.runs.minutes_running(run_id) in (89, 90)
    # Let go on an hour ago: the pause stays out, and so does that hour, in which the
    # next step still waited for its turn.
    world.runs.resume(run_id, by="administrator")
    newest("went_on", hours=1)
    assert world.runs.minutes_running(run_id) in (89, 90)
    # A pause while its pull request's checks run is left out once, not twice.
    world.runs.run_progress(run_id, outcome="checking", detail="2 of 4 checks are running.")
    newest("progress", minutes=40)
    world.runs.pause(run_id, why="It waits for another change.", by="administrator")
    newest("paused", minutes=20)
    assert world.runs.minutes_running(run_id) in (109, 110)


@pytest.mark.asyncio
async def test_the_time_the_next_step_waits_for_its_turn_is_not_time_under_way(
    world: Any,  # noqa: F811
) -> None:
    from engineering_control.db.models import RunEvent

    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run_id = UUID(world.runs.start_delivery(world.item_id, toolchain=world.toolchain)["id"])
    await world.step("prepare", _prepared())
    with world.sessions.begin() as session:
        for event in session.scalars(select(RunEvent).where(RunEvent.run_id == run_id)):
            session.delete(event)

    def happened(kind: str, **ago: int) -> None:
        with world.sessions.begin() as session:
            at = datetime.now(UTC) - timedelta(**ago)
            session.add(RunEvent(run_id=run_id, kind=kind, step="s", position=1, created_at=at))

    # Its first step took an hour, ten hours ago. The next has waited since: for an
    # account, for a sandbox, for room in the cluster. One hour counts.
    with world.sessions.begin() as session:
        run = session.get(SandboxRun, run_id)
        run.started_at = datetime.now(UTC) - timedelta(hours=10)
    happened("began", hours=10)
    happened("ended", hours=9)
    assert world.run(str(run_id))["state"] == "running"
    assert world.runs.minutes_running(run_id) in (59, 60)
    # It began an hour ago: the wait stays out and the hour counts.
    happened("began", hours=1)
    assert world.runs.minutes_running(run_id) in (119, 120)
    # A task of the platform's own that comes between two steps is not a wait for a turn.
    happened("ended", minutes=50)
    happened("decided", minutes=30)
    happened("began", minutes=20)
    assert world.runs.minutes_running(run_id) in (119, 120)
    # Nor is the wait left out twice when the run is held during it.
    happened("ended", minutes=15)
    happened("paused", minutes=10)
    happened("went_on", minutes=5)
    assert world.runs.minutes_running(run_id) in (104, 105)
    # From where it is taken up again, its step waits for its turn as well.
    happened("taken_up", minutes=4)
    assert world.runs.minutes_running(run_id) in (105, 106)
    # And when it is let go on after it was taken up held: the wait stays out when its
    # step begins, too.
    happened("paused", minutes=3)
    happened("went_on", minutes=2)
    happened("began", minutes=1)
    assert world.runs.minutes_running(run_id) in (106, 107)


# --- a run that failed is taken up again ---------------------------------------------------


@pytest.mark.asyncio
async def test_a_run_that_failed_keeps_its_volume_and_is_taken_up_at_the_step_that_failed(
    world: Any,  # noqa: F811
) -> None:
    failed = await _failed_at_implement(world)
    run_id = UUID(failed["id"])
    claim = pods.workspace_claim(run_id)
    # Nothing of it runs, and what it had made is still there.
    assert world.fake.pods == {}
    assert claim in world.fake.claims
    stands = world.runs.amendments(run_id)["take_up"]
    assert (stands["can"], stands["at"], stands["times"]) == (True, "implement", 0)
    assert stands["until"] is not None

    # It lay failed for five hours: that is not time its flow's allowance counts.
    with world.sessions.begin() as session:
        run = session.get(SandboxRun, run_id)
        run.started_at = datetime.now(UTC) - timedelta(hours=5, minutes=10)
        run.finished_at = datetime.now(UTC) - timedelta(hours=5)
    assert world.runs.minutes_running(run_id) >= 300
    taken = world.runs.take_up(run_id, by="administrator")
    assert (taken["state"], taken["at"]) == ("running", "implement")
    assert world.runs.minutes_running(run_id) in (9, 10)
    again = world.run(failed["id"])
    assert (again["state"], again["outcome"]) == ("running", "taken_up")
    assert again["detail"] == "Taken up again at implement by the administrator."
    assert again["finished_at"] is None and again["data"]["taken_up"] == 1
    assert [(step["name"], step["state"]) for step in again["steps"]] == [
        ("prepare", "succeeded"),
        ("install", "succeeded"),
        ("tests", "succeeded"),
        ("implement", "failed"),
        ("implement", "pending"),
    ]
    # The step is given what the one that failed was given, and nothing of how that went.
    before, after = again["steps"][-2]["input"], again["steps"][-1]["input"]
    assert after["round"] == before["round"] == 1
    assert not {"went", "prompt", "model", "notes", "chose"} & set(after)
    with world.sessions() as session:
        assert session.scalars(select(KeptVolume)).all() == []
        kinds = list(
            session.scalars(
                select(RunEvent.kind).where(RunEvent.run_id == run_id).order_by(RunEvent.created_at)
            )
        )
    assert kinds[-1] == "taken_up" and "finished" in kinds

    # It runs on the same volume: neither the clone nor the installation is done again.
    await world.launcher.tick()
    assert _pod(world) == "implement"
    pod = world.fake.only_pod()
    mounted = {
        v["persistentVolumeClaim"]["claimName"]
        for v in pod["spec"]["volumes"]
        if "persistentVolumeClaim" in v
    }
    assert claim in mounted
    world.fake.finish(_implemented())
    await world.launcher.tick()
    await world.launcher.tick()
    on = world.run(failed["id"])
    assert on["state"] == "running" and on["steps"][-2]["state"] == "succeeded"
    assert on["steps"][-1]["name"] == "review"
    # A run that is under way is not one to take up.
    with pytest.raises(ProjectConflict, match="not failed"):
        world.runs.take_up(run_id, by="administrator")
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_run_taken_up_held_waits_for_a_note_before_its_step_begins(world: Any) -> None:  # noqa: F811
    failed = await _failed_at_implement(world)
    run_id = UUID(failed["id"])
    taken = world.runs.take_up(run_id, by="administrator", held=True)
    assert taken["state"] == "running"
    held = world.run(failed["id"])
    assert held["detail"] == (
        "Taken up again at implement by the administrator. It is held until it is let go on."
    )
    assert held["data"]["pause"]["why"] == (
        "Taken up again at implement and held, to be changed first."
    )
    # Nothing begins while it is held; a note for the step is taken.
    await world.launcher.tick()
    await world.launcher.tick()
    assert world.fake.pods == {}
    world.runs.add_note(
        run_id, text="The issue means src/session.ts, not src/sessions.ts.", by="administrator"
    )
    world.runs.resume(run_id, by="administrator")
    await world.launcher.tick()
    assert _pod(world) == "implement"
    assert "The issue means src/session.ts" in json.dumps(world.job())
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_run_is_taken_up_with_what_it_lacked_added_before_the_step_that_failed(
    world: Any,  # noqa: F811
) -> None:
    failed = await _failed_at_implement(world)
    run_id = UUID(failed["id"])
    # What is not on the platform's list is refused, and the run stays as it failed.
    with pytest.raises(ProjectInvalid, match="not something the platform adds by itself"):
        world.runs.take_up(run_id, by="administrator", first={"add": "docker"})
    assert world.run(failed["id"])["state"] == "failed"
    assert pods.workspace_claim(run_id) in world.fake.claims

    taken = world.runs.take_up(run_id, by="administrator", first={"add": "postgres", "keep": True})
    assert (taken["state"], taken["at"]) == ("running", "implement")
    again = world.run(failed["id"])
    assert again["detail"] == (
        "Taken up again at implement by the administrator. provide-1 adds to its sandbox first."
    )
    assert [(s["name"], s["state"]) for s in again["steps"]][-2:] == [
        ("implement", "failed"),
        ("provide-1", "pending"),
    ]
    (made,) = world.runs.amendments(run_id)["made"]
    assert (made["kind"], made["by"]) == ("before", "administrator")
    assert made["why"] == "Given to the run as it was taken up again at implement."
    await world.launcher.tick()
    assert _pod(world) == "provide-1"
    world.fake.finish(_log([_ran("provide folder")]))
    await world.launcher.tick()
    await world.launcher.tick()
    # Then the step that failed, in the round it was in, with the database beside it.
    assert _pod(world) == "implement"
    on = world.run(failed["id"])
    assert on["steps"][-1]["input"]["round"] == 1
    (beside,) = world.fake.only_pod()["spec"]["initContainers"]
    assert beside["name"] == "service-postgres"
    (kept,) = SandboxAdditions(world.sessions).of("falcone-workflow")["kept"]
    assert kept["key"] == "postgres"
    # The supervisor's tool does the same by name, and a blocked run with something
    # added is not one that would only repeat.
    world.fake.finish(_implemented("chatgpt", STUCK))
    await world.launcher.tick()
    await world.launcher.tick()
    assert world.run(failed["id"])["state"] == "failed"
    toolbox = toolbox_from(world.sessions, None)
    asked = {
        "run": failed["id"],
        "reason": "Its tests need Redis.",
        "confidence": "high",
        "add": "redis",
    }
    intent = toolbox._intent("take_up_run", asked)
    assert intent.confirm is None
    assert intent.summary.endswith("where it failed. Redis is added to its sandbox first.")
    with pytest.raises(ProjectInvalid, match="not something the platform adds by itself"):
        toolbox._intent("take_up_run", {**asked, "add": "docker"})
    done = toolbox._perform("take_up_run", asked)
    assert done == {"run": failed["id"], "state": "running", "at": "implement"}
    assert world.run(failed["id"])["steps"][-1]["name"] == "provide-2"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_run_the_cluster_ended_for_a_full_tmp_is_taken_up_with_more_room(
    world: Any,  # noqa: F811
) -> None:
    # On 11 December a run lay failed twice with what the cluster had said of its step,
    # and whoever took it up again had to know what to add. Now the way it failed says it.
    full = 'Usage of EmptyDir volume "tmp" exceeds the limit "4Gi". '
    failed = await _failed_at_implement(world)
    run_id = UUID(failed["id"])
    with world.sessions.begin() as session:
        run = session.get(SandboxRun, run_id)
        run.detail = full
        last = session.scalars(
            select(SandboxStep)
            .where(SandboxStep.run_id == run_id)
            .order_by(SandboxStep.position.desc())
        ).first()
        last.detail = full
    toolbox = toolbox_from(world.sessions, None)
    asked = {"run": failed["id"], "reason": "Its /tmp was full.", "confidence": "high"}
    intent = toolbox._intent("take_up_run", asked)
    assert intent.summary.endswith(
        "where it failed. More room for temporary files is added to its sandbox first."
    )
    done = toolbox._perform("take_up_run", asked)
    assert done == {"run": failed["id"], "state": "running", "at": "implement"}
    again = world.run(failed["id"])
    assert again["detail"] == (
        "Taken up again at implement by the supervisor. provide-1 adds to its sandbox first."
    )
    await world.launcher.tick()
    assert _pod(world) == "provide-1"
    world.fake.finish(_log([_ran("provide folder")]))
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "implement"
    volumes = world.fake.only_pod()["spec"]["volumes"]
    assert next(v for v in volumes if v["name"] == "tmp")["emptyDir"]["sizeLimit"] == "12Gi"
    (kept,) = SandboxAdditions(world.sessions).of("falcone-workflow")["kept"]
    assert kept["key"] == "tmp-room"
    await world.github.aclose()


LOW = (
    "The node was low on resource: ephemeral-storage. Threshold quantity: 25090482140, "
    "available: 25737952Ki. Container step was using 228Ki, request is 0, has larger "
    "consumption of ephemeral-storage. "
)
NO_PLACE = (
    "0/4 nodes are available: 2 node(s) didn't match Pod's node affinity/selector, "
    "2 node(s) had untolerated taint(s)."
)


@pytest.mark.asyncio
async def test_a_node_low_on_disk_is_given_back_what_the_platform_keeps_on_it(
    world: Any,  # noqa: F811
) -> None:
    # On 11 December the sandbox node ran low on disk. The cluster ended two steps for
    # it and placed no third, while the platform kept the volumes of four failed runs
    # on that same disk for a day.
    failed = await _failed_at_implement(world)
    kept = pods.workspace_claim(UUID(failed["id"]))
    assert kept in world.fake.claims
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.launcher.tick()
    assert _pod(world) == "prepare"
    pod = world.fake.only_pod()
    pod["status"] = {"phase": "Failed", "reason": "Evicted", "message": LOW}
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "node_low_on_disk")
    assert ended["detail"].startswith("The sandbox node ran low on disk")
    assert "Threshold quantity: 25090482140" in ended["detail"]
    # Its own volume is not kept, and the one that was kept goes at the next look.
    assert pods.workspace_claim(UUID(run["id"])) not in world.fake.claims
    await world.launcher.tick()
    assert kept not in world.fake.claims
    with world.sessions() as session:
        assert session.scalars(select(KeptVolume)).all() == []
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_step_that_finds_no_place_on_the_node_waits_while_the_platform_makes_room(
    world: Any,  # noqa: F811
) -> None:
    failed = await _failed_at_implement(world)
    kept = pods.workspace_claim(UUID(failed["id"]))
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.launcher.tick()
    pod = world.fake.only_pod()
    pod["status"] = {
        "phase": "Pending",
        "conditions": [{"type": "PodScheduled", "status": "False", "message": NO_PLACE}],
    }

    def waited(minutes: int) -> None:
        with world.sessions.begin() as session:
            step = session.scalars(
                select(SandboxStep).where(SandboxStep.run_id == UUID(run["id"]))
            ).one()
            step.started_at = datetime.now(UTC) - timedelta(minutes=minutes)

    waited(5)
    await world.launcher.tick()
    assert kept in world.fake.claims
    # Past the time a sandbox is given to start, with every node passed over for a
    # taint: the kept volumes are let go, and the step waits on instead of failing.
    waited(11)
    await world.launcher.tick()
    await world.launcher.tick()
    assert kept not in world.fake.claims
    assert world.run(run["id"])["state"] == "running"
    assert _pod(world) == "prepare"
    # Half an hour without a place is the end of it, as ten minutes were before.
    waited(31)
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "not_started")
    assert "untolerated taint" in ended["detail"]
    assert pods.workspace_claim(UUID(run["id"])) not in world.fake.claims
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_kept_volume_is_let_go_when_its_time_is_up_and_the_run_says_so(
    world: Any,  # noqa: F811
) -> None:
    failed = await _failed_at_implement(world)
    run_id = UUID(failed["id"])
    claim = pods.workspace_claim(run_id)
    # Within its time, and within the number that is kept, it stays.
    assert world.runs.volumes_to_let_go(at_most=4) == []
    assert world.runs.volumes_to_let_go(at_most=0) == [claim]
    world.launcher._volumes_looked = float("-inf")
    await world.launcher.tick()
    assert claim in world.fake.claims
    with world.sessions.begin() as session:
        session.scalars(select(KeptVolume)).one().kept_until = datetime.now(UTC) - timedelta(
            minutes=1
        )
    world.launcher._volumes_looked = float("-inf")
    await world.launcher.tick()
    assert claim not in world.fake.claims
    with world.sessions() as session:
        assert session.scalars(select(KeptVolume)).all() == []
    stands = world.runs.taking_up(run_id)
    assert stands["can"] is False and "was let go" in stands["why_not"]
    with pytest.raises(ProjectConflict, match="was let go"):
        world.runs.take_up(run_id, by="administrator")
    await world.github.aclose()


@pytest.mark.asyncio
async def test_work_that_is_nowhere_else_is_kept_before_work_that_is_in_a_pull_request(
    world: Any,  # noqa: F811
) -> None:
    """2 January: three runs whose change was merged and whose image was not built pushed
    out the three that had used their rounds and waited for the administrator's word."""
    failed = await _failed_at_implement(world)
    waiting = UUID(failed["id"])
    now = datetime.now(UTC)
    with world.sessions.begin() as session:
        first = session.get(SandboxRun, waiting)
        merged = [
            SandboxRun(
                kind=first.kind,
                state="failed",
                outcome="not_built",
                project_id=first.project_id,
                title=f"merged {number}",
                data={"pull_request": {"number": number}},
            )
            for number in (1, 2)
        ]
        session.add_all(merged)
        session.flush()
        # Both failed after the one that waits: kept longer, by the clock.
        for hours, run in zip((90, 80), merged, strict=True):
            session.add(
                KeptVolume(
                    claim=pods.workspace_claim(run.id),
                    run_id=run.id,
                    kept_until=now + timedelta(hours=hours),
                )
            )
        newer, older = (pods.workspace_claim(run.id) for run in merged)
    assert world.runs.volumes_to_let_go(at_most=3) == []
    assert world.runs.volumes_to_let_go(at_most=2) == [older]
    assert world.runs.volumes_to_let_go(at_most=1) == [newer, older]


@pytest.mark.asyncio
async def test_what_would_end_the_same_way_is_not_taken_up_until_it_has_more_time(
    world: Any,  # noqa: F811
) -> None:
    failed = await _failed_at_implement(world)
    run_id = UUID(failed["id"])
    with world.sessions.begin() as session:
        run = session.get(SandboxRun, run_id)
        run.outcome = "over_budget"
        # At work for a day and a half: more than any flow allows.
        run.started_at = datetime.now(UTC) - timedelta(hours=36)
        run.finished_at = datetime.now(UTC)
    # What it had made is kept: it can be given more time.
    assert world.runs.keep_volume(run_id, hours=24) is True
    stands = world.runs.taking_up(run_id)
    assert stands["can"] is False and "would end the same way" in stands["why_not"]
    with pytest.raises(ProjectConflict, match="would end the same way"):
        world.runs.take_up(run_id, by="administrator")
    # Nothing but its time is changed for a run that has ended, and no more of it is
    # given than any flow may have: a day.
    why = "It had one step left to take."
    for kind, value in (("rounds", {"rounds": 5}), ("time", {"minutes": 2000})):
        with pytest.raises((ProjectConflict, ProjectInvalid)):
            world.runs.amend(run_id, kind=kind, step=None, value=value, by="administrator", why=why)
    with world.sessions.begin() as session:
        session.get(SandboxRun, run_id).started_at = datetime.now(UTC) - timedelta(hours=10)
    assert world.runs.taking_up(run_id)["can"] is False
    made = world.runs.amend(
        run_id,
        kind="time",
        step=None,
        value={"minutes": 720},
        by="administrator",
        why=why,
    )
    assert made["text"] == "The run may take 720 minutes in all."
    said = world.runs.amendments(run_id)
    assert said["minutes_allowed"] == 720 and said["minutes_taken"] in (599, 600)
    stands = world.runs.taking_up(run_id)
    assert (stands["can"], stands["at"]) == (True, "implement")
    with world.sessions.begin() as session:
        session.get(SandboxRun, run_id).started_at = datetime.now(UTC) - timedelta(hours=36)
    assert world.runs.taking_up(run_id)["can"] is False
    # Where most of that time was a wait for the administrator's word, it was not at
    # work: it would not end the same way, and it can be taken up.
    with world.sessions.begin() as session:
        from engineering_control.db.models import RunEvent

        asked = RunEvent(run_id=run_id, kind="waits", outcome="change_ready", facts={})
        told = RunEvent(run_id=run_id, kind="decided", outcome="publish", facts={})
        session.add_all([asked, told])
        session.flush()
        asked.created_at = datetime.now(UTC) - timedelta(hours=35)
        told.created_at = datetime.now(UTC) - timedelta(hours=1)
    stands = world.runs.taking_up(run_id)
    assert (stands["can"], stands["why_not"], stands["at"]) == (True, None, "implement")
    with world.sessions.begin() as session:
        for event in session.scalars(select(RunEvent).where(RunEvent.run_id == run_id)):
            if event.kind in ("waits", "decided"):
                session.delete(event)
    # Kept for no time at all is not kept.
    with world.sessions.begin() as session:
        session.get(SandboxRun, run_id).outcome = "blocked"
    assert world.runs.keep_volume(run_id, hours=0) is False
    assert world.runs.keep_volume(run_id, hours=1) is True
    # A volume whose run is no longer there is let go.
    with world.sessions.begin() as session:
        session.scalars(select(KeptVolume)).one().run_id = UUID(int=7)
    assert world.runs.volumes_to_let_go(at_most=4) == [pods.workspace_claim(run_id)]
    world.runs.volume_let_go(pods.workspace_claim(run_id))
    assert world.runs.volumes_to_let_go(at_most=4) == []
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_queue_follows_its_run_again_when_it_is_taken_up(world: Any) -> None:  # noqa: F811
    failed = await _failed_at_implement(world)
    run_id = UUID(failed["id"])
    with world.sessions.begin() as session:
        project = session.query(ProjectRecord).filter_by(name="falcone-workflow").one()
        queue = WorkQueue(
            project_id=project.id,
            name="Bugs",
            state="finished",
            at_once=1,
            finished_at=datetime.now(UTC),
        )
        session.add(queue)
        session.flush()
        session.add(
            WorkQueueEntry(
                queue_id=queue.id,
                item_id=world.item_id,
                position=1,
                state="failed",
                run_id=run_id,
                detail="blocked",
            )
        )
        queue_id = queue.id
    world.runs.take_up(run_id, by="supervisor")
    with world.sessions() as session:
        entry = session.scalars(select(WorkQueueEntry)).one()
        queue = session.get(WorkQueue, queue_id)
        assert (entry.state, entry.detail) == ("running", "Taken up again")
        assert (queue.state, queue.finished_at) == ("running", None)
    # The queue's own pass leaves it so while the run is under way.
    Queues(world.sessions, world.runs, Budgets(world.sessions)).advance()
    with world.sessions() as session:
        assert session.scalars(select(WorkQueueEntry)).one().state == "running"
        assert session.get(WorkQueue, queue_id).state == "running"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_the_supervisor_takes_a_run_up_and_asks_when_it_did_so_twice(world: Any) -> None:  # noqa: F811
    failed = await _failed_at_implement(world)
    toolbox = toolbox_from(world.sessions, None)
    asked = {"run": failed["id"], "reason": "The sandbox was lost.", "confidence": "high"}
    # What would be blocked again is the administrator's to send again.
    repeats = toolbox._intent("take_up_run", asked)
    assert repeats.confirm == (
        "The run failed for a reason that taking it up again does not remove."
    )

    def lost() -> None:
        with world.sessions.begin() as session:
            session.get(SandboxRun, UUID(failed["id"])).outcome = "sandbox_lost"

    lost()
    read = toolbox._read_records("get_run", {"run": failed["id"]})
    assert read["take_up"]["can"] is True and read["take_up"]["at"] == "implement"
    intent = toolbox._intent("take_up_run", asked)
    assert intent.confirm is None
    assert "up again at implement, where it failed" in intent.summary
    done = toolbox._perform("take_up_run", asked)
    assert done == {"run": failed["id"], "state": "running", "at": "implement"}
    assert world.run(failed["id"])["detail"] == "Taken up again at implement by the supervisor."
    with pytest.raises(ProjectConflict, match="not failed"):
        toolbox._intent("take_up_run", asked)
    # It fails there again, and again: the third time is the administrator's to say.
    for _ in range(2):
        await world.step("implement", _implemented("chatgpt", STUCK))
        await world.launcher.tick()
        assert world.run(failed["id"])["state"] == "failed"
        lost()
        intent = toolbox._intent("take_up_run", asked)
        if world.run(failed["id"])["data"]["taken_up"] < 2:
            assert intent.confirm is None
            toolbox._perform("take_up_run", asked)
    assert intent.confirm == "This run was taken up again 2 times already."
    await world.github.aclose()


# --- a project keeps what its runs were given ----------------------------------------------


@pytest.mark.asyncio
async def test_what_a_run_was_given_is_kept_and_the_next_run_starts_with_it(world: Any) -> None:  # noqa: F811
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.step("prepare", _prepared())
    await world.step("implement", _implemented("chatgpt", NO_BROWSER))
    await world.launcher.tick()
    assert _pod(world) == "provide-1"
    additions = SandboxAdditions(world.sessions)
    assert additions.of("falcone-workflow")["kept"] == [], "kept once it was added, not before"
    world.fake.finish(ADDED)
    await world.launcher.tick()
    first = world.run(run["id"])
    added = next(step for step in first["steps"] if step["name"] == "provide-1")
    assert "The project keeps Playwright's Chromium for its next runs" in added["detail"]
    (kept,) = additions.of("falcone-workflow")["kept"]
    assert (kept["key"], kept["by"], kept["run"]) == (
        "playwright-chromium",
        "supervisor",
        run["id"],
    )
    assert kept["why"] == "A run showed that its sandbox lacks it (added by provide-1)."
    world.runs.request_cancel(UUID(run["id"]))
    await world.launcher.tick()
    await world.launcher.tick()

    # The next run of the project: what is kept is added after its installation, before
    # any step has to find it missing.
    with world.sessions.begin() as session:
        project = session.query(ProjectRecord).filter_by(name="falcone-workflow").one()
        assert commands_of_project(project, {"prepare": []})["additions"] == ["playwright-chromium"]
    second = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    assert world.run(second["id"])["data"]["toolchain"]["additions"] == ["playwright-chromium"]
    for name in ("prepare", "install"):
        await world.launcher.tick()
        assert _pod(world) == name
        world.fake.finish(_prepared())
        await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "provide-1"
    installed = next(s for s in world.run(second["id"])["steps"] if s["name"] == "install")
    assert "the project keeps it for its runs" in installed["detail"]
    (made,) = world.runs.amendments(UUID(second["id"]))["made"]
    assert made["by"] == "supervisor" and "the project keeps this for its runs" in made["why"]
    world.fake.finish(ADDED)
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "tests"
    env = world.job()["commands"][0]["env"]
    assert env["PLAYWRIGHT_BROWSERS_PATH"] == "/workspace/.provided/ms-playwright"
    names = [step["name"] for step in world.run(second["id"])["steps"]]
    assert names == ["prepare", "install", "provide-1", "tests"]
    await world.github.aclose()


def test_the_administrator_sees_what_a_project_keeps_adds_to_it_and_takes_away(world: Any) -> None:  # noqa: F811
    additions = SandboxAdditions(world.sessions)
    start = additions.of("falcone-workflow")
    assert start["kept"] == [] and {e["key"] for e in start["can_add"]} == set(provide.CATALOGUE)
    with pytest.raises(ProjectInvalid, match="not something the platform adds by itself"):
        additions.add("falcone-workflow", "docker")
    added = additions.add("falcone-workflow", "postgres")
    assert [(e["key"], e["by"]) for e in added["kept"]] == [("postgres", "administrator")]
    assert "postgres" not in {e["key"] for e in added["can_add"]}
    with pytest.raises(ProjectConflict, match="given that already"):
        additions.add("falcone-workflow", "postgres")
    assert additions.remove("falcone-workflow", "postgres")["kept"] == []
    with pytest.raises(ProjectConflict, match="not given that"):
        additions.remove("falcone-workflow", "postgres")
    with world.sessions() as session:
        project = session.query(ProjectRecord).filter_by(name="falcone-workflow").one()
        assert project.sandbox_additions is None
        assert "additions" not in commands_of_project(project, {"prepare": []})
    # What the catalogue does not know is never passed on, whatever was stored.
    assert provide.additions_of([{"key": "docker"}, {"key": "redis"}, "redis", None]) == ["redis"]


# --- an agent that left tests out for want of something -------------------------------------


def test_tests_left_out_for_want_of_something_are_read_from_the_agents_answer() -> None:
    def keys(answer: Any) -> list[str]:
        return [lack["key"] for lack in provide.passed_over(answer)]

    assert keys(LEFT_OUT) == ["playwright-chromium"]
    # It says so without listing a test as skipped.
    said = {
        **LEFT_OUT,
        "tests": [],
        "summary": "Done. Could not run the e2e suite: Chromium unavailable.",
    }
    assert keys(said) == ["playwright-chromium"]
    # A browser that is named where nothing was left out is not a lack.
    ran = {**LEFT_OUT, "tests": [], "summary": "Fixed the launch of Chromium; all tests pass."}
    assert keys(ran) == []
    # Tests left out for a reason the platform cannot add to is not one either.
    other = {**LEFT_OUT, "tests": [], "summary": "Skipped the slow suite: it takes an hour."}
    assert keys(other) == []
    assert keys("not an answer") == [] and keys(None) == []


@pytest.mark.asyncio
async def test_an_agent_that_skipped_the_browser_tests_is_seen_and_the_next_step_has_one(
    world: Any,  # noqa: F811
) -> None:
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.step("prepare", _prepared())
    await world.step("implement", _implemented("chatgpt", LEFT_OUT))
    await world.launcher.tick()
    after = world.run(run["id"])
    # The step did its task: it is not taken again. What it lacked is added before the
    # step that follows, which runs the tests it left out.
    done = after["steps"][-2]
    assert (done["name"], done["state"]) == ("implement", "succeeded")
    assert "implement left tests out for want of it" in done["detail"]
    assert _pod(world) == "provide-1"
    (made,) = world.runs.amendments(UUID(run["id"]))["made"]
    assert "implement left tests out because its sandbox lacks it" in made["why"]
    world.fake.finish(ADDED)
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "review"
    names = [step["name"] for step in world.run(run["id"])["steps"]]
    assert names[-3:] == ["implement", "provide-1", "review"]
    assert all(
        command["env"]["PLAYWRIGHT_BROWSERS_PATH"] == "/workspace/.provided/ms-playwright"
        for command in world.job()["commands"]
        if command.get("env")
    )
    # And the project keeps it: its next run does not find out the same way.
    (kept,) = SandboxAdditions(world.sessions).of("falcone-workflow")["kept"]
    assert kept["key"] == "playwright-chromium"
    assert json.dumps(world.run(run["id"])["data"]["provided"]).count("playwright-chromium") == 1
    await world.github.aclose()


# --- a run that still waits is told again ---------------------------------------------------


def test_a_run_that_waits_is_owed_a_reminder_after_two_eight_and_a_day_then_daily() -> None:
    assert STILL_WAITS == (timedelta(hours=2), timedelta(hours=8), timedelta(hours=24))
    hours = lambda n: timedelta(hours=n)  # noqa: E731
    assert [reminders_due(hours(n)) for n in (0, 1.9, 2, 7.9, 8, 23, 24, 47, 48, 73)] == [
        0, 0, 1, 1, 2, 2, 3, 3, 4, 5,
    ]  # fmt: skip


@pytest.mark.asyncio
async def test_the_administrator_is_told_again_while_a_run_still_waits(world: Any) -> None:  # noqa: F811
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    run_id = UUID(run["id"])
    toolbox = toolbox_from(world.sessions, None)
    transport = FakeTransport()
    channel = ChatChannel(
        world.sessions,
        transport,
        administrator_id=ADMINISTRATOR,
        conversation=toolbox.conversation,
        toolbox=toolbox,
        runs=world.runs,
        queues=Queues(world.sessions, world.runs, Budgets(world.sessions)),
        console_url="https://ade.musematic.ai/",
        digest_hour=25,
    )
    channel.since()
    world.runs.run_waiting(run_id, outcome="ready", detail="2 files changed.")
    now = datetime.now(UTC)
    assert await channel.deliver(now) == 1
    assert transport.texts()[0].startswith("A change is ready: ")
    assert await channel.deliver(now + timedelta(hours=1)) == 0
    assert await channel.deliver(now + timedelta(hours=2, minutes=1)) == 1
    (text,) = transport.texts()
    assert text.startswith("Still waiting for you, for 2 hours: **")
    assert "2 files changed." in text and "Nothing works on it until you decide" in text
    assert text.endswith(f"https://ade.musematic.ai/console/run?id={run['id']}")
    assert await channel.deliver(now + timedelta(hours=3)) == 0
    assert await channel.deliver(now + timedelta(hours=9)) == 1
    assert "for 9 hours" in transport.texts()[0]
    # A channel that was off for days says it once, not once for each day it missed.
    assert await channel.deliver(now + timedelta(days=4, hours=1)) == 1
    assert "for 4 days" in transport.texts()[0]
    assert await channel.deliver(now + timedelta(days=4, hours=2)) == 0
    # Decided: nothing more is said of its waiting.
    world.runs.run_finished(run_id, state="succeeded", outcome="published", detail=None)
    assert await channel.deliver(now + timedelta(days=6)) == 0
    await world.github.aclose()


@pytest.mark.asyncio
async def test_the_message_of_a_failed_run_says_that_it_can_be_taken_up(world: Any) -> None:  # noqa: F811
    toolbox = toolbox_from(world.sessions, None)
    transport = FakeTransport()
    channel = ChatChannel(
        world.sessions,
        transport,
        administrator_id=ADMINISTRATOR,
        conversation=toolbox.conversation,
        toolbox=toolbox,
        runs=world.runs,
        queues=Queues(world.sessions, world.runs, Budgets(world.sessions)),
        console_url=None,
        digest_hour=25,
    )
    channel.since()
    await _failed_at_implement(world)
    assert await channel.deliver() == 1
    (text,) = transport.texts()
    assert text.startswith("A run failed: **")
    assert "It can be taken up again at implement, with what its steps made so far, until " in text
    assert text.rstrip().endswith("UTC: on its page, or tell me to.")
    await world.github.aclose()


# --- through the console ---------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_console_takes_a_run_up_and_sets_what_a_project_keeps(world: Any) -> None:  # noqa: F811
    from fastapi.testclient import TestClient

    from engineering_control.config import Settings
    from engineering_control.dashboard.app import create_app
    from engineering_control.dashboard.repository import DashboardRepository

    failed = await _failed_at_implement(world)
    password = "correct horse battery staple"  # noqa: S105 - deterministic test fixture
    repository = DashboardRepository(str(world.sessions.kw["bind"].url))
    repository.initialize_password_sync(password)
    client = TestClient(
        create_app(
            settings=Settings(database_url=str(repository.engine.url)),
            repository=repository,
            session_key=b"g" * 48,
        ),
        base_url="https://ade.musematic.ai",
        headers={"Origin": "https://ade.musematic.ai"},
    )
    kept = "/api/dashboard/projects/falcone-workflow/sandbox-additions"
    take = f"/api/dashboard/runs/{failed['id']}/take-up"
    with client:
        assert client.get(kept).status_code == 401
        token = client.get("/login/challenge").json()["csrf_token"]
        client.post("/login", data={"csrf_token": token, "password": password})

        def post(path: str, **fields: Any) -> Any:
            csrf = client.get("/api/dashboard/session").json()["csrf_token"]
            return client.post(path, json={"csrf_token": csrf, **fields})

        assert client.get(kept).json()["kept"] == []
        assert client.get("/api/dashboard/projects/nobody/sandbox-additions").status_code == 404
        assert post(kept, key="docker").status_code == 422
        assert [e["key"] for e in post(kept, key="redis").json()["kept"]] == ["redis"]
        assert post(kept, key="redis").status_code == 409
        assert post(kept, key="redis", kept=False).json()["kept"] == []

        page = client.get(f"/api/dashboard/runs/{failed['id']}").json()
        assert page["followed"]["take_up"]["can"] is True
        assert post(take, add=["docker"]).status_code == 422
        assert client.get(f"/api/dashboard/runs/{failed['id']}").json()["state"] == "failed"
        said = post(take, held=True, add=["postgres"], keep=True)
        assert said.status_code == 200, said.text
        assert (said.json()["state"], said.json()["at"]) == ("running", "implement")
        again = client.get(f"/api/dashboard/runs/{failed['id']}").json()
        assert again["steps"][-1]["name"] == "provide-1"
        assert again["followed"]["paused"]["by"] == "administrator"
        assert post(take).status_code == 409
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_changed_run_taken_up_follows_the_platforms_flow_as_it_is_now(world: Any) -> None:  # noqa: F811
    # A run that was changed carries its flow. On 9 December two runs carried the bug
    # flow as it was before a pull request in conflict was brought up to date: taken
    # up again after that was deployed, they were refused the merge as before.
    failed = await _failed_at_implement(world)
    run_id = UUID(failed["id"])
    world.runs.take_up(run_id, by="administrator", first={"add": "postgres"})
    await world.launcher.tick()
    world.fake.finish(_log([_ran("provide folder")]))
    await world.launcher.tick()
    await world.launcher.tick()
    world.fake.finish(_implemented("chatgpt", STUCK))
    await world.launcher.tick()
    await world.launcher.tick()
    assert world.run(failed["id"])["state"] == "failed"

    # What the run carries is the platform's own flow as it was before the change.
    def earlier(raw: dict[str, Any]) -> dict[str, Any]:
        ids = [task["id"] for task in raw["tasks"]]
        gone = ids[ids.index("behind") : ids.index("add_update") + 1]
        raw = {**raw, "tasks": [dict(task) for task in raw["tasks"] if task["id"] not in gone]}
        for task in raw["tasks"]:
            if task["id"] in ("checks", "merge"):
                task["next"] = {k: v for k, v in task["next"].items() if k != "conflicts"}
        return raw

    with world.sessions.begin() as session:
        run = session.get(SandboxRun, run_id)
        data = dict(run.data)
        assert not data["flow_carried"] and data["flow"]["version"] == 0
        carried = [task["id"] for task in data["flow_document"]["tasks"]]
        assert "provide-1" in carried and "behind" in carried
        run.data = {
            **data,
            "flow_unamended": earlier(data["flow_unamended"]),
            "flow_document": earlier(data["flow_document"]),
        }
    with world.sessions() as session:
        stale = session.get(SandboxRun, run_id).data["flow_document"]
        assert "behind" not in [task["id"] for task in stale["tasks"]]

    taken = world.runs.take_up(run_id, by="administrator")
    assert (taken["state"], taken["at"]) == ("running", "implement")
    assert world.run(failed["id"])["detail"] == (
        "Taken up again at implement by the administrator. It follows its flow as the "
        "platform has it now, with what was changed for it."
    )
    with world.sessions() as session:
        data = session.get(SandboxRun, run_id).data
    tasks = {task["id"]: task for task in data["flow_document"]["tasks"]}
    # The platform's own as it is now, and what was changed for the run is still made.
    assert tasks["checks"]["next"]["conflicts"] == "behind" and "add_update" in tasks
    assert tasks["provide-1"]["task"] == provide.TASK
    assert "provide-1" not in [task["id"] for task in data["flow_unamended"]["tasks"]]
    assert "behind" in [task["id"] for task in data["flow_unamended"]["tasks"]]
    # Taken up once more with nothing changed since, it is not said again.
    await world.launcher.tick()
    world.fake.finish(_implemented("chatgpt", STUCK))
    await world.launcher.tick()
    await world.launcher.tick()
    assert world.run(failed["id"])["state"] == "failed"
    world.runs.take_up(run_id, by="administrator")
    assert world.run(failed["id"])["detail"] == "Taken up again at implement by the administrator."
    await world.github.aclose()


@pytest.mark.asyncio
async def test_more_rounds_go_on_with_the_change_the_run_made(
    world: Any,  # noqa: F811
) -> None:
    # On 19 December #2199's run ended one finding short of its third round with its
    # reviewed change kept; more rounds started the item again from main, where #2162's
    # restart of 18 December had lost its change and run out of rounds once more. A run
    # that can still be taken up goes on with its change, held for its notes if asked.
    failed = await _failed_at_implement(world)
    run_id = UUID(failed["id"])
    with world.sessions.begin() as session:
        run = session.get(SandboxRun, run_id)
        run.outcome = "changes_requested"
        run.detail = "The reviewer asks for changes. That was round 3, the last one."
    toolbox = toolbox_from(world.sessions, None)
    asked = {
        "run": failed["id"],
        "reason": "Each round fixed what it was asked to.",
        "confidence": "high",
        "held": True,
    }
    intent = toolbox._intent("extend_correction", asked)
    assert intent.summary.endswith(
        "up again at implement with its change, with 5 rounds of correction instead of 3. "
        "It is held until it is let go on."
    ), intent.summary
    done = toolbox._perform("extend_correction", asked)
    assert done == {
        "run": failed["id"],
        "state": "running",
        "at": "implement",
        "rounds": 5,
        "kept": True,
        "held": True,
    }, done
    again = world.run(failed["id"])
    assert again["id"] == failed["id"] and again["data"]["max_rounds"] == 5
    assert "It has 5 rounds of correction." in again["detail"]
    assert again["data"]["pause"]["by"] == "supervisor"
    # The step it failed at is taken again in the round it was in.
    assert again["steps"][-1]["name"] == "implement"
    assert again["steps"][-1]["input"]["round"] == 1
    # Only the one run: nothing was started from main.
    with world.sessions() as session:
        runs = session.scalars(
            select(SandboxRun).where(SandboxRun.item_id == UUID(str(world.item_id)))
        ).all()
    assert [str(r.id) for r in runs] == [failed["id"]]
    await world.github.aclose()


ASKED_FOR = {
    "decision": "REQUEST_CHANGES",
    "summary": "One query reads the whole table.",
    "findings": [
        {"severity": "major", "file": "src/session.ts", "description": "Read by the key."}
    ],
}


async def _out_of_rounds(world: Any) -> UUID:  # noqa: F811
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.step("prepare", _prepared())
    for _round in (1, 2, 3):
        await world.step("implement", _implemented())
        await world.step("review", _reviewed(ASKED_FOR))
    failed = world.run(run["id"])
    assert (failed["state"], failed["outcome"]) == ("failed", "changes_requested")
    return UUID(run["id"])


@pytest.mark.asyncio
async def test_code_that_needs_changes_is_not_judged_again_as_it_stands(
    world: Any,  # noqa: F811
) -> None:
    # On 2 January falcone-workflow #492 was taken up at the review that had asked for a
    # change: the second reader passed the same code, and it was merged with its fault.
    run_id = await _out_of_rounds(world)
    with pytest.raises(ProjectConflict, match="no round left"):
        world.runs.take_up(run_id, by="administrator")
    assert world.run(str(run_id))["state"] == "failed"

    taken = world.runs.take_up(run_id, by="administrator", rounds=5)
    assert (taken["state"], taken["at"]) == ("running", "implement")
    again = world.run(str(run_id))
    assert "goes back to implement with what review asked for, in round 4" in again["detail"]
    step = again["steps"][-1]
    assert (step["name"], step["state"], step["input"]["round"]) == ("implement", "pending", 4)
    await world.launcher.tick()
    assert _pod(world) == "implement"
    told = json.dumps(world.job())
    assert "Read by the key." in told and '"codex"' in told
    world.fake.finish(_implemented())
    await world.launcher.tick()
    await world.launcher.tick()
    on = world.run(str(run_id))["steps"][-1]
    assert (on["name"], on["input"]["round"]) == ("review", 4)
    await world.github.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("noted", [True, False])
async def test_a_held_run_is_judged_anew_only_where_its_judge_has_a_note(
    world: Any,  # noqa: F811
    noted: bool,
) -> None:
    run_id = await _out_of_rounds(world)
    world.runs.take_up(run_id, by="administrator", held=True)
    # Its rounds are still used up: let go on as it is, it would only be judged again.
    with pytest.raises(ProjectConflict, match="Give the run more rounds"):
        world.runs.resume(run_id, by="administrator")
    assert pause_of(world.run(str(run_id))["data"]) is not None
    if noted:
        world.runs.add_note(
            run_id,
            text="Reading the whole table is fine here: it has ten rows.",
            by="administrator",
            step="review",
        )
    else:
        world.runs.merge_data(run_id, {"max_rounds": 4})
    world.runs.resume(run_id, by="administrator")
    await world.launcher.tick()
    assert _pod(world) == ("review" if noted else "implement")
    assert ("it has ten rows" if noted else "Read by the key.") in json.dumps(world.job())
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_held_run_sent_back_to_its_writer_goes_there_once(
    world: Any,  # noqa: F811
) -> None:
    # On 2 January falcone #2525, out of rounds, was taken up held, granted one round and
    # sent back to implement. It went there by itself when it was let go on; the order
    # stood, asked for one more round after that, and the run failed with its correction
    # made and not read.
    run_id = await _out_of_rounds(world)
    world.runs.take_up(run_id, by="administrator", held=True)
    why = "Two exact points are left."
    world.runs.merge_data(run_id, {"max_rounds": 4})
    world.runs.amend(run_id, kind="back", step="implement", value={}, by="administrator", why=why)
    world.runs.resume(run_id, by="administrator")
    stands = world.run(str(run_id))
    assert (stands["steps"][-1]["name"], stands["steps"][-1]["input"]["round"]) == ("implement", 4)
    assert stands["data"]["send_back"] is None
    with world.sessions() as session:
        order = session.scalar(
            select(RunAmendment).where(RunAmendment.run_id == run_id, RunAmendment.kind == "back")
        )
        assert order is not None and order.used_at is not None
        assert order.used_position == stands["steps"][-2]["position"]
    await world.step("implement", _implemented())
    on = world.run(str(run_id))
    assert on["state"] == "running"
    assert (on["steps"][-1]["name"], on["steps"][-1]["input"]["round"]) == ("review", 4)
    await world.github.aclose()


@pytest.mark.asyncio
async def test_the_fix_of_a_bug_is_given_more_rounds_as_a_delivery_is(
    world: Any,  # noqa: F811
) -> None:
    # On 26 December the fix of falcone #2332 ended on its third round, two findings short,
    # and the supervisor was refused: only deliveries had rounds. A run of a flow goes on
    # with its change; where that is gone, there is no item to start again from main.
    failed = await _failed_at_implement(world)
    run_id = UUID(failed["id"])
    with world.sessions.begin() as session:
        run = session.get(SandboxRun, run_id)
        run.kind = "flow"
        run.outcome = "changes_requested"
        run.detail = "The reviewer asks for changes. That was round 3, the last one."
    toolbox = toolbox_from(world.sessions, None)
    asked = {"run": failed["id"], "reason": "Each round came closer.", "confidence": "high"}
    intent = toolbox._intent("extend_correction", asked)
    assert intent.summary.endswith("with 5 rounds of correction instead of 3."), intent.summary
    done = toolbox._perform("extend_correction", asked)
    assert (done["run"], done["rounds"], done["kept"]) == (failed["id"], 5, True)
    assert world.run(failed["id"])["data"]["max_rounds"] == 5

    # It ran out of those too: five is the ceiling, for this run as for any.
    with world.sessions.begin() as session:
        run = session.get(SandboxRun, run_id)
        run.state, run.outcome = "failed", "changes_requested"
        run.finished_at = datetime.now(UTC)
        for step in session.scalars(select(SandboxStep).where(SandboxStep.run_id == run_id)):
            step.state = "failed" if step.state == "pending" else step.state
    with pytest.raises(ProjectConflict, match="already had 5 rounds"):
        toolbox._intent("extend_correction", asked)

    # Its volume is gone: a run without an item is refused, and nothing is started.
    with world.sessions.begin() as session:
        run = session.get(SandboxRun, run_id)
        run.data = {key: value for key, value in run.data.items() if key != "max_rounds"}
        for row in session.scalars(select(KeptVolume).where(KeptVolume.run_id == run_id)):
            session.delete(row)
        run.finished_at = datetime.now(UTC) - timedelta(days=30)
    stands = world.runs.taking_up(run_id)
    assert not stands["can"], stands
    with pytest.raises(ProjectConflict):
        toolbox._intent("extend_correction", asked)
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_take_up_the_administrator_confirmed_and_held_is_theirs_to_let_go(
    world: Any,  # noqa: F811
) -> None:
    # On 19 December a held take-up the administrator had confirmed was let go on by the
    # supervisor itself, before the administrator had read the notes put on it.
    failed = await _failed_at_implement(world)
    run_id = UUID(failed["id"])
    toolbox = toolbox_from(world.sessions, None)
    asked = {
        "run": failed["id"],
        "reason": "Corrected notes go on first.",
        "confidence": "high",
        "held": True,
        "_hold_by": "administrator",
    }
    done = toolbox._perform("take_up_run", asked)
    assert done["held"] is True
    assert pause_of(world.run(failed["id"])["data"])["by"] == "administrator"
    intent = toolbox._intent("resume_run", {"run": str(run_id), "reason": "Notes are on."})
    assert intent.confirm == "The administrator paused this run."
    world.runs.resume(run_id, by="administrator")
    await world.github.aclose()
