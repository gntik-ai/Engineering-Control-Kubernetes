"""Tokens, limits and time in the line of calls: a call holds its share of the project's
review tokens from when it is sent, not while it waits; a run that stops leaves the
line; a run says how many calls go before it and about how long; and one switch empties
the line, so that a deployment loses no call."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from engineering_control.dashboard import parent_choice, review_budget
from engineering_control.dashboard.accounts import Accounts
from engineering_control.db.models import (
    BacklogItem,
    ChoiceReview,
    ChoiceRun,
    ModelCall,
    ProjectReviewBudget,
    ProviderAccount,
    SandboxRun,
)
from engineering_control.models import calls
from engineering_control.models.sealing import seal
from engineering_control.models.service import ModelError, Models, Question, Reply
from engineering_control.models.wire import Wire
from engineering_control.sandbox.runs import LeaseHeld
from tests.lined import Lined
from tests.test_dashboard_web import _authenticated_client
from tests.test_models_api import OTHER_KEY, SEALING
from tests.test_orphans import answer, listing, start
from tests.test_project_coverage import seed
from tests.test_sandbox_delivery import world as world  # noqa: F401 - the fixture
from tests.test_workspace_progress import post

GOOD = {"decision": "PASS", "summary": "Fine."}
SHAPE: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["decision", "summary"],
    "properties": {"decision": {"type": "string"}, "summary": {"type": "string"}},
}


def asked(prompt: str = "The question.") -> Question:
    return Question(
        choices=(("openai", "gpt-test"),),
        system="The rules.",
        prompt=prompt,
        schema=SHAPE,
        max_tokens=500,
        seconds=30,
    )


class Provider:
    """Stands where the provider is: every call takes a moment and uses 110 tokens."""

    def __init__(self, seconds: float = 0.1) -> None:
        self.seconds = seconds
        self.out = self.most = 0
        self.sent: list[tuple[float, str]] = []

    async def __call__(self, held: Any, model: str, put: Question, prompt: str, **_: Any) -> Wire:
        self.sent.append((time.monotonic(), put.prompt))
        self.out += 1
        self.most = max(self.most, self.out)
        try:
            await asyncio.sleep(self.seconds)
        finally:
            self.out -= 1
        return Wire(json.dumps(GOOD), model, 100, 10, 0)


class Line:
    """A console's database with one OpenAI key whose lane is ``wide``, and the model
    client in front of a stand-in for the provider."""

    def __init__(self, tmp_path: Path, wide: int = 2, seconds: float = 0.1) -> None:
        self.client, self.repo = _authenticated_client(tmp_path)
        self.sessions = self.repo.sessions
        self.project = self.repo.projects.identity_of("falcone")
        accounts = Accounts(self.sessions)
        self.account = UUID(accounts.create(name="OpenAI key", provider="openai")["id"])
        accounts.key_stored(self.account, seal(SEALING, self.account, OTHER_KEY))
        accounts.update(self.account, questions_at_once=wide)
        self.models = Models(self.sessions, SEALING)
        self.provider = Provider(seconds)
        self.models._call = self.provider  # type: ignore[method-assign]

    def budget(self) -> tuple[int, int, int | None]:
        with self.sessions() as db:
            row = db.get_one(ProjectReviewBudget, self.project)
            return row.used, row.reserved, row.required

    def limit(self, tokens: int) -> None:
        with self.sessions.begin() as db:
            row = db.get(ProjectReviewBudget, self.project)
            if row is None:
                db.add(
                    ProjectReviewBudget(
                        project_id=self.project, token_limit=tokens, used=0, reserved=0
                    )
                )
            else:
                row.token_limit, row.required = tokens, None

    def tickets(self) -> list[ModelCall]:
        with self.sessions() as db:
            return list(db.scalars(select(ModelCall).order_by(ModelCall.joined_at)))

    def close(self) -> None:
        self.client.close()


@pytest.fixture
def line(tmp_path: Path) -> Any:
    made = Line(tmp_path)
    yield made
    made.close()


# --- tokens are held when a call is sent -------------------------------------------------


def test_fifty_calls_that_wait_hold_nothing_and_the_project_stops_at_what_was_used(
    line: Line,
) -> None:
    size = review_budget.reservation_size(asked())
    # Room for two calls out at once while ten answers were counted, and for one alone
    # for a while longer: every answer uses 110 tokens.
    limit = 2 * size + 10 * 110 + 50
    line.limit(limit)
    line.provider.seconds = 0.2
    # A call is sent while it fits beside nothing: while the limit less what was used
    # is at least what one call holds. The call sent last is the one that used it up.
    expected = (limit - size) // 110 + 1
    assert 12 <= expected < 50

    async def one(number: int) -> str:
        try:
            await review_budget.ask_review(
                line.sessions,
                line.project,
                line.models,
                asked(f"question {number}"),
                "connection_review",
                patient=True,
            )
        except review_budget.ReviewBudgetHeld as held:
            return "held: " + str(held)
        return "answered"

    async def fifty() -> tuple[list[str], tuple[int, int, int | None]]:
        tasks = [asyncio.create_task(one(number)) for number in range(50)]
        # While they wait their turn, two are out and hold; forty-eight hold nothing.
        await asyncio.sleep(0.06)
        midway = line.budget()
        return list(await asyncio.gather(*tasks)), midway

    ended, midway = asyncio.run(fifty())
    assert midway[1] <= 2 * size, "only what is out holds: the calls that wait hold nothing"
    assert midway[2] is None, "the project is not held for the calls that wait"
    answered = ended.count("answered")
    # Had every call held from when it joined, two would have been admitted and
    # forty-eight refused at once. Now a call that does not fit beside those that are
    # out waits for them, and the project stops only where the next call would not fit
    # even alone: exactly when what was used leaves no room for one.
    assert answered == expected, (answered, expected)
    assert line.provider.most == 2 and len(line.provider.sent) == answered
    used, reserved, required = line.budget()
    assert (used, reserved) == (110 * answered, 0)
    assert required is not None, "what is short is written with the project's tokens"
    held = [said for said in ended if said.startswith("held: ")]
    assert len(held) == 50 - answered
    assert all("review tokens are used up" in said and "Raise the limit" in said for said in held)
    # The calls that were refused were never sent: their tickets say so, and hold nothing.
    kept = line.tickets()
    assert sum(ticket.outcome == "held" for ticket in kept) >= 1
    assert all(not ticket.held for ticket in kept)
    assert sum(ticket.sent_at is not None for ticket in kept) == answered


def test_a_call_sent_back_as_busy_holds_nothing_while_it_waits_again(line: Line) -> None:
    size = review_budget.reservation_size(asked())
    line.limit(10 * size)
    with calls.asking(
        "orphan_parent", project=line.project, patient=True, hold=size, hold_key=None
    ):
        ticket = calls.joined(
            line.sessions, provider="openai", model="gpt-test", account=line.account
        )
    assert line.budget()[1] == 0, "joined, it holds nothing"
    assert calls.enter(line.sessions, ticket, line.account).sent
    assert line.budget()[1] == size, "sent, it holds its share"
    calls.back(line.sessions, ticket, line.account, pause=0.0, reason="429")
    assert line.budget()[1] == 0, "sent back, it waits again and holds nothing"
    assert calls.enter(line.sessions, ticket, line.account, probe=True).sent
    assert line.budget()[1] == size
    # Whoever asked counts what was held, once.
    with line.sessions.begin() as db:
        mine = db.get_one(ModelCall, ticket)
        mine.hold_key = key = uuid4()
    with line.sessions.begin() as db:
        assert calls.held_by(db, key) == size and calls.held_by(db, key) == 0
    # A hold nobody counted is given back when its call ended long ago.
    with calls.asking("orphan_parent", project=line.project, hold=size, hold_key=uuid4()):
        lost = calls.joined(
            line.sessions, provider="openai", model="gpt-test", account=line.account
        )
    calls.ended(line.sessions, ticket, tokens=1)
    assert calls.enter(line.sessions, lost, line.account).sent
    calls.ended(line.sessions, lost, outcome="interrupted", tokens=None)
    before = line.budget()[1]
    with line.sessions.begin() as db:
        db.get_one(ModelCall, lost).ended_at = datetime.now(UTC) - timedelta(minutes=16)
        calls.tidy(db)
    assert line.budget()[1] == before - size


# --- a run at a limit leaves the line --------------------------------------------------------


class Counted:
    def __init__(self, seconds: float = 0.05) -> None:
        self.seconds, self.asked = seconds, 0

    async def ask(self, question: Question, *, retry: bool) -> Reply:  # noqa: ARG002
        ((provider, model),) = question.choices
        self.asked += 1
        await asyncio.sleep(self.seconds)
        usage = {"tokens": 40, "cost": 0.001}
        return Reply(answer("none"), "", provider, model, uuid4(), "Test", usage, 0.2, 1)


def four_orphans(repo: Any, data: dict[str, Any], limit: int) -> None:
    with repo.sessions.begin() as db:
        db.add(
            ProjectReviewBudget(project_id=data["project"], token_limit=limit, used=0, reserved=0)
        )
        for number in (41, 42, 43, 45):
            item = db.scalars(select(BacklogItem).where(BacklogItem.issue_number == number)).one()
            item.issue_state = "open"


def test_a_run_whose_project_has_no_room_is_held_with_what_the_rest_needs_and_leaves_the_line(
    tmp_path: Path,
) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        data = seed(repo)
        four_orphans(repo, data, 10_000_000)
        assert start(client).status_code == 200
        model = Lined(repo.sessions, Counted())

        async def through() -> None:
            for _ in range(10):
                if not await parent_choice.tick(repo.sessions, model):  # type: ignore[arg-type]
                    return

        async def refused_where_it_is_sent() -> None:
            # One answer, with room for everything.
            assert await parent_choice.tick(repo.sessions, model)  # type: ignore[arg-type]
            # The next question is admitted while the project has room, and waits its
            # turn holding nothing. Before it is sent the room is gone: other reviews of
            # the project used it.
            call = parent_choice._prepare(repo.sessions)
            assert isinstance(call, parent_choice._Call)
            assert parent_choice._admit(repo.sessions, call)
            with repo.sessions.begin() as db:
                row = db.get_one(ProjectReviewBudget, data["project"])
                assert row.reserved == 0, "admitted, it holds nothing"
                row.token_limit = row.used + 10
            await parent_choice._asked(repo.sessions, model, call)  # type: ignore[arg-type]
            await through()

        asyncio.run(refused_where_it_is_sent())
        held = listing(client)["run"]
        assert (held["state"], held["done"]) == ("held", 1), held
        # It says what is short, and what the rest of the run is expected to use.
        assert "review tokens are used up" in held["detail"]
        assert "The rest of this run" in held["detail"] and "not asked about" in held["detail"]
        # It left the line: nothing of it is out, waits, or holds.
        assert held["out"] == 0 and held["line"] is None
        with repo.sessions() as db:
            assert (
                db.scalars(select(ChoiceReview).where(ChoiceReview.claimed_at.is_not(None))).all()
                == []
            )
            budget = db.get_one(ProjectReviewBudget, data["project"])
            assert (budget.used, budget.reserved) == (40 * held["done"], 0)
            outcomes = [ticket.outcome for ticket in db.scalars(select(ModelCall))]
            assert "held" in outcomes and all(not t.held for t in db.scalars(select(ModelCall)))
            left = db.scalars(select(ChoiceReview).where(ChoiceReview.state == "queued")).all()
            assert len(left) == 4 - held["done"], "what was not sent is asked again, not failed"
        # The limit is raised and the run resumed: the rest is asked.
        with repo.sessions.begin() as db:
            row = db.get_one(ProjectReviewBudget, data["project"])
            row.token_limit, row.required = 10_000_000, None
        resumed = post(client, f"orphans/runs/{held['id']}/control", action="resume")
        assert resumed.status_code == 200, resumed.text
        asyncio.run(through())
        done = listing(client)["run"]
        assert (done["state"], done["done"], done["failed"]) == ("complete", 4, 0)
    finally:
        client.close()


def test_what_a_stopped_run_has_waiting_is_taken_away_and_what_is_out_comes_back(
    line: Line,
) -> None:
    line.provider.seconds = 2.0
    with line.sessions.begin() as db:
        db.get_one(ProviderAccount, line.account).questions_at_once = 1
    run = uuid4()

    async def ask(prompt: str, after: float) -> str:
        await asyncio.sleep(after)
        try:
            with calls.asking("orphan_parent", run=run, patient=True):
                await line.models.ask(asked(prompt), retry=False)
        except ModelError as error:
            return f"{error.label}: {error}"
        return "answered"

    async def stopped() -> list[str]:
        async def stop() -> None:
            # Not a fixed moment: a slow machine joins the line late, so wait for both.
            for _try in range(90):
                await asyncio.sleep(0.02)
                if sum(t.state == "waiting" for t in line.tickets()) == 2:
                    break
            with line.sessions.begin() as db:
                assert calls.take_away(db, run) == 2

        *said, _none = await asyncio.gather(
            ask("out", 0.0), ask("waits", 0.05), ask("waits too", 0.1), stop()
        )
        return said

    said = asyncio.run(stopped())
    assert said[0] == "answered", "what was out came back"
    assert said[1].startswith("taken: ") and said[2].startswith("taken: ")
    assert [prompt for _at, prompt in line.provider.sent] == ["out"], "what waited was never sent"
    assert sorted((t.state, t.outcome) for t in line.tickets()) == [
        ("done", ""),
        ("failed", "taken"),
        ("failed", "taken"),
    ]


def test_a_question_to_a_subscription_holds_when_it_is_given_its_account(world: Any) -> None:  # noqa: F811
    with world.sessions.begin() as db:
        db.add(
            ProviderAccount(
                name="claude one",
                provider="claude",
                state="ready",
                credential_generation=1,
                max_concurrent=1,
            )
        )
        project = db.scalars(select(calls.ProjectReviewBudget.project_id)).first()
    from engineering_control.db.models import ProjectRecord

    with world.sessions.begin() as db:
        project = db.scalars(select(ProjectRecord.id)).first()
        db.add(ProjectReviewBudget(project_id=project, token_limit=1000, used=0, reserved=0))
    run, key = uuid4(), uuid4()

    def question(hold: int, key: UUID) -> Any:
        who = calls.Who("orphan_parent", project, run, "answer", hold=hold, hold_key=key)
        made = world.runs.start_question(
            provider="claude",
            model="haiku",
            system="You sort.",
            prompt="The record.",
            title="Q",
            who=who.as_data(),
        )
        return made, world.runs.work_of(made).step_id

    def reserved() -> int:
        with world.sessions() as db:
            return db.get_one(ProjectReviewBudget, project).reserved

    _first, first = question(600, key)
    second_run, second = question(600, uuid4())
    assert reserved() == 0, "asked, they hold nothing"
    assert world.runs.lease(first) is not None
    assert reserved() == 600, "given its account, the first holds"
    world.runs.step_started(first, None)
    # The second waits for the account, and holds nothing while it does.
    assert world.runs.lease(second) is None and reserved() == 600
    # The run that asked them stops: what waits is taken away, its question is stopped
    # before a sandbox starts, and what is out stays out.
    with world.sessions.begin() as db:
        assert calls.take_away(db, run) == 1
        assert db.get_one(SandboxRun, second_run).cancel_requested is True
    # The first comes back, and whoever asked counts what it held.
    world.runs.step_finished(first, state="succeeded", outcome="answered", detail=None)
    with world.sessions.begin() as db:
        assert calls.held_by(db, key) == 600
    # A question whose project has no room when its turn comes is given no account.
    _third, third = question(600, uuid4())
    with world.sessions.begin() as db:
        db.get_one(ProjectReviewBudget, project).used = 700
    with pytest.raises(LeaseHeld, match="review tokens are used up"):
        world.runs.lease(third)
    with world.sessions() as db:
        row = db.get_one(ProjectReviewBudget, project)
        assert (row.reserved, row.required) == (600, 600)
        ticket = db.scalars(select(ModelCall).order_by(ModelCall.joined_at.desc())).first()
        assert ticket is not None and (ticket.state, ticket.outcome) == ("failed", "held")


# --- emptying the line -------------------------------------------------------------------------


def test_while_the_line_is_emptied_nothing_is_sent_and_what_is_out_comes_back(line: Line) -> None:
    line.provider.seconds = 0.4
    run = uuid4()

    async def ask(prompt: str, after: float) -> str:
        await asyncio.sleep(after)
        with calls.asking("orphan_parent", run=run, patient=True):
            await line.models.ask(asked(prompt), retry=False)
        return "answered"

    async def emptied() -> None:
        first = asyncio.create_task(ask("out", 0.0))
        await asyncio.sleep(0.1)
        assert calls.drain(line.sessions, True) == {"draining": True}
        second = asyncio.create_task(ask("after", 0.0))
        await first
        await asyncio.sleep(0.5)
        # What was out came back; what joined after the switch waits, though the lane
        # has room, and says why.
        assert [prompt for _at, prompt in line.provider.sent] == ["out"]
        shown = calls.listing(line.sessions)
        assert shown["line"]["draining"] and shown["line"]["since"]
        assert (shown["line"]["out"], shown["line"]["waiting"]) == (0, 1)
        with line.sessions() as db:
            stands = calls.ahead(db, run)
        assert stands is not None and (stands["waiting"], stands["why"]) == (1, "emptied")
        assert stands["about_seconds"] is None, "nobody can say how long"
        assert not second.done()
        # Let go, it is sent without anyone asking again.
        assert calls.drain(line.sessions, False) == {"draining": False}
        assert await asyncio.wait_for(second, 15) == "answered"
        assert calls.listing(line.sessions)["line"]["draining"] is False

    asyncio.run(emptied())
    assert [prompt for _at, prompt in line.provider.sent] == ["out", "after"]
    # The switch from the console.
    assert post(line.client, "../../calls/line", draining=True).status_code == 200
    assert line.client.get("/api/dashboard/calls").json()["line"]["draining"] is True
    assert post(line.client, "../../calls/line", draining=False).status_code == 200


def test_no_step_is_given_an_account_while_the_line_is_emptied(world: Any) -> None:  # noqa: F811
    with world.sessions.begin() as db:
        db.add(
            ProviderAccount(
                name="claude one", provider="claude", state="ready", credential_generation=1
            )
        )
    made = world.runs.start_question(
        provider="claude", model="haiku", system="You sort.", prompt="The record.", title="Q"
    )
    step = world.runs.work_of(made).step_id
    calls.drain(world.sessions, True)
    assert world.runs.line_emptied() and world.runs.lease(step) is None
    calls.drain(world.sessions, False)
    assert not world.runs.line_emptied() and world.runs.lease(step) is not None


def test_a_deployment_with_the_line_emptied_loses_no_call(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        data = seed(repo)
        four_orphans(repo, data, 10_000_000)
        assert start(client).status_code == 200
        model = Lined(repo.sessions, Counted())

        async def one_answer() -> None:
            assert await parent_choice.tick(repo.sessions, model)  # type: ignore[arg-type]

        asyncio.run(one_answer())
        # The line is emptied. Two questions of the run are in it and wait, as a process
        # that is about to be replaced has them: claimed, their tickets never sent.
        calls.drain(repo.sessions, True)
        assert parent_choice._prepare(repo.sessions) == parent_choice._IDLE, "nothing new is put"
        calls.drain(repo.sessions, False)
        waiting: list[UUID] = []
        for _ in range(2):
            call = parent_choice._prepare(repo.sessions)
            assert isinstance(call, parent_choice._Call)
            assert parent_choice._admit(repo.sessions, call)
            with calls.asking(
                "orphan_parent", project=call.project, run=call.run, hold_key=call.review
            ):
                calls.joined(repo.sessions, provider="fixture", model="analysis", account=uuid4())
            waiting.append(call.review)
        calls.drain(repo.sessions, True)
        assert calls.listing(repo.sessions)["line"] | {"since": None} == {
            "draining": True,
            "since": None,
            "out": 0,
            "waiting": 2,
        }
        # The deployment: the process that asked is gone, and a new one starts.
        parent_choice._HELD.clear()
        assert parent_choice.recover(repo.sessions) == 2
        with repo.sessions() as db:
            for key in waiting:
                review = db.get_one(ChoiceReview, key)
                assert (review.state, review.claimed_at) == ("queued", None), (
                    "asked again, not lost"
                )
            assert sorted(t.outcome for t in db.scalars(select(ModelCall))) == [
                "",
                "taken",
                "taken",
            ]
        assert parent_choice.recover(repo.sessions) == 0
        calls.drain(repo.sessions, False)

        async def rest() -> None:
            for _ in range(10):
                if not await parent_choice.tick(repo.sessions, model):  # type: ignore[arg-type]
                    return

        asyncio.run(rest())
        done = listing(client)["run"]
        assert (done["state"], done["done"], done["failed"], done["uncounted"]) == (
            "complete",
            4,
            0,
            0,
        )
    finally:
        client.close()


# --- how long ---------------------------------------------------------------------------------


def test_about_how_long_is_said_from_the_lane_and_the_calls_before() -> None:
    # A free place and nobody before it: at once, whatever a call takes.
    assert calls.about_wait(0, 1, 2, None) == 0
    # A lane 2 wide and full, a call takes 40 seconds: the first that waits goes when one
    # of the two comes back, taken to be half done.
    assert calls.about_wait(0, 2, 2, 40.0) == 20
    assert calls.about_wait(1, 2, 2, 40.0) == 20
    assert calls.about_wait(2, 2, 2, 40.0) == 60
    assert calls.about_wait(6, 2, 2, 40.0) == 140
    # A lane that is closed sends nothing until it opens.
    assert calls.about_wait(0, 0, 2, 40.0, closed=90.0) == 90
    assert calls.about_wait(2, 2, 2, 40.0, closed=90.0) == 150
    # Where it has to wait and no call was ever answered there, nobody knows.
    assert calls.about_wait(3, 2, 2, None) is None


def test_about_how_long_a_run_waits_is_within_a_third_of_what_it_then_took(line: Line) -> None:
    line.provider.seconds = 0.8
    ahead_of, mine = uuid4(), uuid4()

    async def ask(run: UUID, prompt: str) -> None:
        with calls.asking("orphan_parent", run=run, patient=True):
            await line.models.ask(asked(prompt), retry=False)

    async def measured() -> tuple[dict[str, Any], float]:
        # Calls that were answered: how long one takes in this lane is known from them.
        await asyncio.gather(*(ask(uuid4(), "earlier") for _ in range(4)))
        # A run with two out and six waiting, put in front; then the run that asks.
        calls.mark(line.sessions, ahead_of, "front")
        others = [asyncio.create_task(ask(ahead_of, f"other {n}")) for n in range(8)]
        for _ in range(300):
            # Until all eight are in the line: two out, six waiting.
            await asyncio.sleep(0.01)
            if sum(ticket.run_id == ahead_of for ticket in line.tickets()) == 8:
                break
        waits = asyncio.create_task(ask(mine, "mine"))
        stands = None
        for _ in range(200):
            # As soon as its question is in the line.
            await asyncio.sleep(0.01)
            with line.sessions() as db:
                stands = calls.ahead(db, mine)
            if stands is not None:
                break
        said_at = time.monotonic()
        await asyncio.gather(*others, waits)
        sent_at = next(at for at, prompt in line.provider.sent if prompt == "mine")
        return stands or {}, sent_at - said_at

    stands, took = asyncio.run(measured())
    # The calls of the run that was put in front go before it: those that waited when
    # it joined, eight where none was sent yet, fewer where some were sent meanwhile.
    assert (stands["waiting"], stands["why"]) == (1, "") and 0 <= stands["in_front"] <= 8
    about = stands["about_seconds"]
    assert about is not None and abs(about - took) <= took / 3, (about, took, stands)
    assert line.provider.most == 2


def test_when_a_run_is_expected_to_end_is_within_a_third_of_what_it_then_took(line: Line) -> None:
    line.provider.seconds = 0.6

    async def ask(run: UUID, prompt: str) -> None:
        with calls.asking("orphan_parent", run=run, patient=True):
            await line.models.ask(asked(prompt), retry=False)

    async def measured(run: UUID) -> tuple[float, float]:
        tasks = [asyncio.create_task(ask(run, f"record {n}")) for n in range(20)]
        # Asked when eight of the twenty records are answered.
        while sum(task.done() for task in tasks) < 8:  # noqa: ASYNC110 - a count, no event
            await asyncio.sleep(0.02)
        said_at = time.monotonic()
        with line.sessions() as db:
            pace = calls.pace(db, run)
            # As a run says it: twelve records left, one call each so far.
            made = ChoiceRun(id=run, state="running", total=20, done=8, failed=0)
            stands = parent_choice.stands(db, made)
        assert pace["per_second"] and pace["calls"] >= 8
        expected = datetime.fromisoformat(stands["expected_end"]) - datetime.now(UTC)
        await asyncio.gather(*tasks)
        return expected.total_seconds(), time.monotonic() - said_at

    # What is left is expected at the pace so far. A machine that is busy for the first
    # part alone makes that pace a slow one: it is measured again then, with a run of its
    # own. An expectation worked out wrongly is wrong each time.
    seen: list[tuple[float, float]] = []
    for _ in range(3):
        run = uuid4()
        expected, took = asyncio.run(measured(run))
        seen.append((expected, took))
        if abs(expected - took) <= took / 3:
            break
    else:
        pytest.fail(f"(expected, took), three times: {seen}")
    # A run that does not ask, or has nothing left, says nothing.
    with line.sessions() as db:
        held = ChoiceRun(id=run, state="held", total=20, done=8, failed=0)
        assert parent_choice.stands(db, held) == {"line": None, "expected_end": None}
        through = ChoiceRun(id=run, state="running", total=20, done=20, failed=0)
        assert parent_choice.stands(db, through)["expected_end"] is None
