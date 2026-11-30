"""Whose turn it is in the line of calls: the runs in turn, the higher class first, and
what the administrator says of a run."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from engineering_control.db.models import ModelCall, ProviderAccount, SandboxRun, SandboxStep
from engineering_control.models import calls
from tests.test_dashboard_web import _authenticated_client
from tests.test_sandbox_delivery import world  # noqa: F401 - ``world`` is a fixture


class Line:
    """One account that takes one call at a time, and the calls that wait for it."""

    def __init__(self, world: Any) -> None:  # noqa: F811
        self.world = world
        with world.sessions.begin() as session:
            account = ProviderAccount(
                name="claude one",
                provider="claude",
                state="ready",
                credential_generation=1,
                max_concurrent=1,
            )
            session.add(account)
            session.flush()
            self.account = account.id

    def question(self, run: UUID, workflow: str = "coverage", klass: str = "") -> UUID:
        who = {"workflow": workflow, "run": str(run), **({"klass": klass} if klass else {})}
        made = self.world.runs.start_question(
            provider="claude", model="m", system="s", prompt="p", title="Q", who=who
        )
        step: UUID = self.world.runs.work_of(made).step_id
        return step

    def work(self) -> UUID:
        """A step of a flow that delivers an item."""
        with self.world.sessions.begin() as session:
            run = SandboxRun(
                kind="deliver_issue",
                state="running",
                title="Deliver",
                cancel_requested=False,
                data={},
            )
            session.add(run)
            session.flush()
            step = SandboxStep(
                run_id=run.id,
                position=1,
                name="implement",
                state="pending",
                provider="claude",
                attempt=0,
            )
            session.add(step)
            session.flush()
            return step.id

    def out(self, among: list[UUID]) -> list[UUID]:
        with self.world.sessions() as session:
            return list(
                session.scalars(
                    select(ModelCall.step_id).where(
                        ModelCall.state == "out", ModelCall.step_id.in_(among)
                    )
                )
            )

    def back(self, step: UUID) -> None:
        self.world.runs.step_started(step, None)
        self.world.runs.step_finished(step, state="succeeded", outcome="answered", detail=None)

    def joined(self, steps: list[UUID]) -> list[UUID]:
        """The steps join the line while the account is taken, in that order, and the
        account is then free: whose turn it is is the line's to say, not who asks first."""
        taken = self.question(uuid4())
        assert self.world.runs.lease(taken) is not None, "the account was free"
        self.world.runs.step_started(taken, None)
        for step in steps:
            assert self.world.runs.lease(step) is None
        self.world.runs.step_finished(taken, state="succeeded", outcome="answered", detail=None)
        return steps

    def served(self, steps: list[UUID]) -> list[UUID]:
        """The steps in the order the account takes them, one at a time: every waiting
        step asks at every pass, as the launcher has them ask."""
        order: list[UUID] = []
        waiting = list(steps)
        while waiting:
            for step in waiting:
                self.world.runs.lease(step)
            got = self.out(waiting)
            assert len(got) == 1, "one account, one at a time"
            order.append(got[0])
            waiting.remove(got[0])
            self.back(got[0])
        return order

    def sent(self) -> int:
        with self.world.sessions() as session:
            return int(
                session.scalar(
                    select(func.count())
                    .select_from(ModelCall)
                    .where(ModelCall.account_id == self.account, ModelCall.sent_at.is_not(None))
                )
                or 0
            )


def test_a_short_run_is_not_behind_a_long_one(world: Any) -> None:  # noqa: F811
    line = Line(world)
    long_run, short_run = uuid4(), uuid4()
    # A long run joined first with four calls, and its first is out.
    long_calls = [line.question(long_run) for _ in range(4)]
    for step in long_calls:
        world.runs.lease(step)
    assert line.out(long_calls) == [long_calls[0]]
    # A short run joins with two. They are served in turn, the run the account served
    # longest ago first, and the short run is done before the long one.
    short_calls = [line.question(short_run) for _ in range(2)]
    for step in short_calls:
        assert world.runs.lease(step) is None
    line.back(long_calls[0])
    assert line.served([*long_calls[1:], *short_calls]) == [
        short_calls[0],
        long_calls[1],
        short_calls[1],
        long_calls[2],
        long_calls[3],
    ]


def test_the_higher_class_goes_first_and_the_lowest_is_not_left_for_ever(
    world: Any,  # noqa: F811
) -> None:
    line = Line(world)
    # What the administrator waits for goes before work on items, that before a run
    # they started, and that before what runs by itself, in whatever order they joined.
    auto = line.question(uuid4(), "automatic_review")
    started = line.question(uuid4())
    work = line.work()
    asked = line.question(uuid4(), "supervisor")
    assert line.served(line.joined([auto, started, work, asked])) == [asked, work, started, auto]
    with world.sessions() as session:
        classes = dict(session.execute(select(ModelCall.step_id, ModelCall.klass)).all())
    assert [classes[step] for step in (asked, work, started, auto)] == [
        "now",
        "work",
        "run",
        "auto",
    ]
    # A run that started itself says so, whatever its review is called.
    assert calls.class_of("coverage", said="auto") == "auto"
    assert calls.class_of("coverage") == "run" and calls.class_of("", "evaluation") == "auto"
    assert calls.Who.of({"workflow": "x", "klass": "nonsense"}).klass == ""  # type: ignore[union-attr]

    # One call in every ten goes to the lowest class that waits, however many of a
    # higher class stand in front of it.
    # Calls are sent until the next one is the tenth, counting the one that takes the
    # account while the others join.
    every = calls.LOWEST_EVERY
    if (line.sent() + 1) % every != every - 1:
        fill = (every - 1 - line.sent() - 2) % every or every
        line.served(line.joined([line.question(uuid4()) for _ in range(fill)]))
    left = line.question(uuid4(), "automatic_review")
    others = [line.question(uuid4()) for _ in range(2)]
    assert line.served(line.joined([*others, left]))[0] == left


def test_a_run_is_held_put_in_front_and_let_go(world: Any) -> None:  # noqa: F811
    line = Line(world)
    held_run, front_run = uuid4(), uuid4()
    held = line.question(held_run)
    waiting = line.question(uuid4())
    front = line.question(front_run, "automatic_review")
    assert calls.mark(world.sessions, held_run, "hold") == {
        "run_id": str(held_run),
        "mark": "held",
    }
    calls.mark(world.sessions, front_run, "front")
    line.joined([held, waiting, front])
    for step in (held, waiting, front):
        world.runs.lease(step)
    # The run in front goes before everything, whatever its class; the held one has no turn.
    assert line.out([held, waiting, front]) == [front]
    shown = {run["run_id"]: run for run in calls.listing(world.sessions)["runs"]}
    assert (shown[str(held_run)]["mark"], shown[str(front_run)]["mark"]) == ("held", "front")
    assert (shown[str(front_run)]["out"], shown[str(held_run)]["waiting"]) == (1, 1)
    assert shown[str(front_run)]["says"] == "Runs by itself"
    line.back(front)
    assert line.served([waiting]) == [waiting]
    assert world.runs.lease(held) is None, "held"
    # Let go, it takes its turn again.
    assert calls.mark(world.sessions, held_run, "release")["mark"] is None
    assert world.runs.lease(held) is not None
    with pytest.raises(ValueError):
        calls.mark(world.sessions, held_run, "drop")


def test_a_run_is_marked_from_the_console(tmp_path: Any) -> None:
    client, _repo = _authenticated_client(tmp_path)
    try:
        run = uuid4()
        path = f"/api/dashboard/calls/runs/{run}/"
        csrf = client.get("/api/dashboard/session").json()["csrf_token"]
        assert client.post(path + "hold", json={"csrf_token": "x" * 40}).status_code == 403
        held = client.post(path + "hold", json={"csrf_token": csrf})
        assert held.status_code == 200 and held.json()["mark"] == "held", held.text
        assert client.get("/api/dashboard/calls").json()["runs"][0]["mark"] == "held"
        assert client.post(path + "front", json={"csrf_token": csrf}).json()["mark"] == "front"
        assert client.post(path + "release", json={"csrf_token": csrf}).json()["mark"] is None
        assert client.get("/api/dashboard/calls").json()["runs"] == []
        assert client.post(path + "drop", json={"csrf_token": csrf}).status_code == 404
    finally:
        client.close()
