"""The line for accounts with an API key: an account is a lane that takes four questions
at once unless it says otherwise, a model can have a narrower lane of its own, a lane is
closed while its provider says it is busy, and a run puts its questions side by side."""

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

from engineering_control.dashboard import parent_choice
from engineering_control.dashboard.project_records import ProjectInvalid
from engineering_control.db.models import (
    BacklogItem,
    ModelCall,
    ProjectReviewBudget,
    ProviderAccount,
)
from engineering_control.models import calls, service
from engineering_control.models.service import ModelError, Question, Reply
from engineering_control.models.wire import Wire, WireError
from tests.test_dashboard_web import _authenticated_client
from tests.test_models_api import GOOD, Asked, question
from tests.test_models_api import asked as asked  # noqa: F401 - the fixture
from tests.test_orphans import answer, listing, start
from tests.test_project_coverage import seed
from tests.test_sandbox_delivery import world as world  # noqa: F401 - the fixture


class Lanes:
    """Stands where the provider is: every call takes a moment, and how many were out
    at once, to each account and to each model, is kept."""

    def __init__(self, seconds: float = 0.12) -> None:
        self.seconds = seconds
        self.out: dict[Any, int] = {}
        self.most: dict[Any, int] = {}
        self.sent: list[tuple[float, str, str, str]] = []
        # The question the provider refuses once, and how.
        self.refuse: dict[str, WireError] = {}

    async def __call__(
        self, held: Any, model: str, asked: Question, prompt: str, **_more: Any
    ) -> Wire:
        self.sent.append((time.monotonic(), held.name, model, asked.prompt))
        if asked.prompt in self.refuse:
            raise self.refuse.pop(asked.prompt)
        for key in (held.name, (held.name, model), "all"):
            self.out[key] = self.out.get(key, 0) + 1
            self.most[key] = max(self.most.get(key, 0), self.out[key])
        try:
            await asyncio.sleep(self.seconds)
        finally:
            for key in (held.name, (held.name, model), "all"):
                self.out[key] -= 1
        return Wire(json.dumps(GOOD), model, 100, 10, 0)


def named(model: str, prompt: str = "The question.") -> Question:
    return Question(
        choices=(("deepseek", model),),
        system="The rules.",
        prompt=prompt,
        schema=question().schema,
        max_tokens=2000,
        seconds=30,
    )


async def patiently(models: Any, asked: Question, run: UUID) -> Reply:
    """Asked as a run asks: it waits in the line for as long as its turn takes."""
    with calls.asking("orphan_parent", run=run, patient=True):
        found: Reply = await models.ask(asked, retry=False)
        return found


def tickets(sessions: Any) -> list[ModelCall]:
    with sessions() as db:
        return list(db.scalars(select(ModelCall).order_by(ModelCall.joined_at)))


@pytest.mark.asyncio
async def test_an_account_takes_four_at_once_and_a_model_set_to_one_never_two(
    asked: Asked,  # noqa: F811
) -> None:
    account = asked.account("DeepSeek one", "deepseek")
    # Its lane, as the Accounts page shows it: four wide until it is given its own.
    shown = asked.state(account)
    assert (shown["questions_at_once"], shown["questions_at_once_set"]) == (4, False)
    assert shown["model_lanes"] == {}
    # "This model, one at a time."
    changed = asked.accounts.update(account, model_lanes={"Slow-Model": 1})
    assert changed["model_lanes"] == {"Slow-Model": 1}
    for wrong in ({"slow": 0}, {"slow": "many"}, {"": 1}, {"slow": 65}):
        with pytest.raises(ProjectInvalid):
            asked.accounts.update(account, model_lanes=wrong)
    with pytest.raises(ProjectInvalid, match="between 1 and 64"):
        asked.accounts.update(account, questions_at_once=0)

    provider = Lanes()
    asked.models._call = provider  # type: ignore[method-assign]
    run = uuid4()
    replies = await asyncio.gather(
        *(patiently(asked.models, named("slow-model"), run) for _ in range(4)),
        *(patiently(asked.models, named("fast-model"), run) for _ in range(9)),
    )
    assert len(replies) == 13 and all(reply.data == GOOD for reply in replies)
    # The model with a lane of its own never had two out; the account never more than
    # four; and the other model was not held back by the one that waits for its lane.
    assert provider.most["DeepSeek one", "slow-model"] == 1
    assert 2 <= provider.most["DeepSeek one"] <= 4
    assert provider.most["DeepSeek one", "fast-model"] >= 2
    kept = tickets(asked.sessions)
    assert len(kept) == 13 and {ticket.state for ticket in kept} == {"done"}
    assert all(ticket.sent_at is not None and ticket.account_id == account for ticket in kept)
    assert any(ticket.sent_at > ticket.joined_at for ticket in kept), "some waited their turn"

    # The page of calls says how wide the lane is and which model has its own.
    (lane,) = [row for row in calls.listing(asked.sessions)["lanes"] if row["id"] == str(account)]
    assert (lane["kind"], lane["width"], lane["closed_until"]) == ("api", 4, None)
    assert lane["model_lanes"] == {"Slow-Model": 1}

    # A wider lane takes more at once, and a model's lane is taken away by leaving it out.
    asked.accounts.update(account, questions_at_once=6, model_lanes={})
    assert asked.state(account)["questions_at_once_set"] is True
    # Long enough for six to be out together on a slow runner too.
    wider = Lanes(seconds=0.5)
    asked.models._call = wider  # type: ignore[method-assign]
    await asyncio.gather(*(patiently(asked.models, named("slow-model"), run) for _ in range(8)))
    assert 5 <= wider.most["DeepSeek one", "slow-model"] <= 6
    await asked.http.aclose()


@pytest.mark.asyncio
async def test_a_lane_told_to_wait_sends_nothing_until_then_and_goes_on_by_itself(
    asked: Asked,  # noqa: F811
    monkeypatch: Any,
) -> None:
    account = asked.account("DeepSeek one", "deepseek")
    asked.accounts.update(account, questions_at_once=2)
    monkeypatch.setattr(service, "BUSY_WAITS", (0.1, 0.1))
    asked.models._sleep = asyncio.sleep
    provider = Lanes(seconds=0.25)
    # The provider refuses the second call while the first is out, and says for how long.
    provider.refuse = {
        "two": WireError("busy", "DeepSeek answered 429: slow down.", retry_after=0.9)
    }
    asked.models._call = provider  # type: ignore[method-assign]
    run = uuid4()

    async def later(prompt: str, after: float) -> Reply:
        await asyncio.sleep(after)
        return await patiently(asked.models, named("model-a", prompt), run)

    async def looked() -> dict[str, Any]:
        # The refusal comes back after a third of a second, and later on a busy machine:
        # the page is read until it says so, within the time the lane is closed.
        for _look in range(60):
            await asyncio.sleep(0.05)
            (lane,) = calls.listing(asked.sessions)["lanes"][:1] or ({"closed_until": None},)
            if lane["closed_until"] is not None:
                break
        return lane

    began = time.monotonic()
    *replies, lane = await asyncio.gather(
        later("one", 0.0), later("two", 0.05), later("three", 0.1), later("four", 0.15), looked()
    )
    assert all(reply.data == GOOD for reply in replies), "all four were answered in the end"
    # While it was closed the page said so, and why.
    assert lane["closed_until"] is not None and "429" in lane["closed_why"]
    order = [prompt for _at, _account, _model, prompt in provider.sent]
    refused_at = provider.sent[1][0]
    assert order[:2] == ["one", "two"], "two wide: both went out"
    # Nothing was sent while the lane was closed, although the first call came back and
    # left room: not the two that waited, and not the refused one again before the time
    # the provider gave.
    after = [at for at, *_rest in provider.sent[2:]]
    assert len(after) == 3 and min(after) - refused_at >= 0.85
    # When it opened, the call that was refused was in front of those never sent: it
    # went with the first of them, the lane being two wide, and the last waited.
    assert sorted(order[2:4]) == ["three", "two"] and order[4] == "four"
    assert time.monotonic() - began < 6, "it went on by itself"
    assert provider.most["all"] == 2
    kept = {ticket.about or str(ticket.id): ticket for ticket in tickets(asked.sessions)}
    assert len(kept) == 4 and all(ticket.state == "done" for ticket in kept.values())
    assert sum(ticket.returned_at is not None for ticket in kept.values()) == 1
    # The account is ready again, and its lane open.
    assert asked.state(account)["state"] == "ready"
    (lane,) = calls.listing(asked.sessions)["lanes"][:1]
    assert lane["closed_until"] is None
    await asked.http.aclose()


@pytest.mark.asyncio
async def test_a_question_takes_the_first_account_whose_lane_has_room(
    asked: Asked,  # noqa: F811
) -> None:
    first = asked.account("DeepSeek one", "deepseek")
    second = asked.account("DeepSeek two", "deepseek")
    asked.accounts.update(first, questions_at_once=1)
    asked.accounts.update(second, questions_at_once=1)
    # Calls long enough, and the questions far enough apart, for a slow runner too.
    provider = Lanes(seconds=1.0)
    asked.models._call = provider  # type: ignore[method-assign]
    run = uuid4()

    async def later(after: float) -> Reply:
        await asyncio.sleep(after)
        return await patiently(asked.models, named("model-a"), run)

    replies = await asyncio.gather(later(0.0), later(0.3), later(0.45))
    # The second question found the first account's lane full and took the other; the
    # third waited in one of them. Neither account ever had two.
    assert [reply.account for reply in replies[:2]] == ["DeepSeek one", "DeepSeek two"]
    assert provider.most["DeepSeek one"] == 1 and provider.most["DeepSeek two"] == 1
    assert provider.most["all"] == 2

    # A lane that is closed for long is not waited for by an asker that does not wait
    # in the line: it is told there is no account now, as before.
    with asked.sessions.begin() as db:
        for account in db.scalars(select(ProviderAccount)):
            account.state = "limited"
            account.limited_until = datetime.now(UTC) + timedelta(minutes=5)
    with pytest.raises(ModelError) as none:
        await asked.models.ask(named("model-a"))
    assert (none.value.label, none.value.later) == ("no_account", True)
    assert len(provider.sent) == 3, "nothing was sent to a closed lane"
    await asked.http.aclose()


@pytest.mark.asyncio
async def test_an_asker_that_gives_up_waiting_for_room_does_not_close_the_account(
    asked: Asked,  # noqa: F811
    monkeypatch: Any,
) -> None:
    account = asked.account("DeepSeek one", "deepseek")
    asked.accounts.update(account, questions_at_once=1)
    monkeypatch.setattr(calls, "IMPATIENT_SECONDS", 0.3)
    provider = Lanes(seconds=2.0)
    asked.models._call = provider  # type: ignore[method-assign]

    async def impatient() -> str:
        await asyncio.sleep(0.1)
        # Not a run: it waits for room only as long as it waits for a busy provider.
        with pytest.raises(ModelError) as gave_up:
            await asked.models.ask(named("model-a", "second"))
        return f"{gave_up.value.label}: {gave_up.value}"

    reply, said = await asyncio.gather(
        patiently(asked.models, named("model-a"), uuid4()), impatient()
    )
    assert reply.data == GOOD
    assert said.startswith("busy: ") and "has no room now" in said
    # It was never sent, its ticket says why, and the provider having said nothing, the
    # account is not closed for anybody.
    assert [prompt for *_rest, prompt in provider.sent] == ["The question."]
    assert asked.state(account)["state"] == "ready"
    kept = sorted((ticket.state, ticket.outcome) for ticket in tickets(asked.sessions))
    assert kept == [
        ("done", ""),
        ("failed", "no_room"),
    ]
    # An account that is paused while a question waits for it is not sent the question.
    waiting = Lanes(seconds=0.6)
    asked.models._call = waiting  # type: ignore[method-assign]

    async def paused_meanwhile() -> None:
        await asyncio.sleep(0.2)
        asked.accounts.update(account, paused=True)

    async def second_in_line() -> ModelError:
        await asyncio.sleep(0.05)
        with pytest.raises(ModelError) as told:
            await patiently(asked.models, named("model-a", "waits"), uuid4())
        return told.value

    first, told, _none = await asyncio.gather(
        patiently(asked.models, named("model-a", "out"), uuid4()),
        asyncio.wait_for(second_in_line(), 20),
        paused_meanwhile(),
    )
    assert first.data == GOOD
    assert "paused or signed out" in str(told) and told.later is True
    assert [prompt for *_rest, prompt in waiting.sent] == ["out"]
    asked.accounts.update(account, paused=False)
    # A question that waits and that nobody looks after any more is closed as lost.
    with calls.asking("orphan_parent", run=uuid4(), patient=True):
        left = calls.joined(asked.sessions, provider="deepseek", model="model-a", account=account)
    with asked.sessions.begin() as db:
        db.get_one(ModelCall, left).seen_at = datetime.now(UTC) - timedelta(minutes=11)
    calls.listing(asked.sessions)
    with asked.sessions() as db:
        gone = db.get_one(ModelCall, left)
        assert (gone.state, gone.outcome) == ("lost", "nobody waited for it")
    await asked.http.aclose()


class Counted:
    """A model behind an API key: how many questions were out at once is kept."""

    def __init__(self, seconds: float = 0.05) -> None:
        self.seconds = seconds
        self.out = self.most = self.asked = 0

    async def ask(self, question: Question, *, retry: bool) -> Reply:  # noqa: ARG002
        ((provider, model),) = question.choices
        self.out += 1
        self.asked += 1
        self.most = max(self.most, self.out)
        await asyncio.sleep(self.seconds)
        self.out -= 1
        return Reply(
            answer("none"),
            "",
            provider,
            model,
            uuid4(),
            "Test",
            {"tokens": 40, "cost": 0.001},
            0.2,
            1,
        )


def test_a_run_puts_its_questions_to_an_api_account_side_by_side(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        data = seed(repo)
        with repo.sessions.begin() as db:
            db.add(
                ProjectReviewBudget(
                    project_id=data["project"], token_limit=900_000, used=0, reserved=0
                )
            )
            wide = parent_choice.room(db, "fixture")
            # Four open issues with no User Story.
            for number in (41, 42, 43, 45):
                item = db.scalars(
                    select(BacklogItem).where(BacklogItem.issue_number == number)
                ).one()
                item.issue_state = "open"
        assert wide == 4
        model = Counted()
        assert start(client).status_code == 200
        total = listing(client)["run"]["total"]
        assert total == 4

        async def through() -> None:
            # Until the first answer is paid the run does not know what a question
            # costs, and asks one; then as many as the lane is wide.
            assert await parent_choice.tick(repo.sessions, model)  # type: ignore[arg-type]
            assert (model.asked, model.most) == (1, 1)
            for _ in range(25):
                if not await parent_choice.tick(repo.sessions, model):  # type: ignore[arg-type]
                    return
            raise AssertionError("The run did not finish")

        asyncio.run(through())
        ended = listing(client)["run"]
        assert (ended["state"], ended["done"], ended["out"]) == ("complete", total, 0)
        assert model.asked == total and model.most == min(wide, total - 1)

        async def as_the_worker_does() -> None:
            # The worker waits for no question: each is asked in a task of its own, so
            # one that waits for a closed lane keeps no other run from asking.
            # Its answers take long enough for the worker to put the next ones meanwhile,
            # however slow the machine.
            again = Counted(seconds=1.5)
            assert start(client, again=True).status_code == 200
            assert await parent_choice.tick(repo.sessions, again, wait=False)  # type: ignore[arg-type]
            assert again.asked == 0 and len(parent_choice._SLOW) == 1, "asked in the background"
            # One question is out and nothing is paid yet: no other is put beside it.
            assert not await parent_choice.tick(repo.sessions, again, wait=False)  # type: ignore[arg-type]
            for _ in range(60):
                await asyncio.gather(*parent_choice._SLOW)
                # As the worker does: it puts what may go out, and only then sleeps.
                while await parent_choice.tick(repo.sessions, again, wait=False):  # type: ignore[arg-type]
                    pass
                if not parent_choice._SLOW:
                    break
            assert (again.asked, again.most) == (total, min(wide, total - 1))

        asyncio.run(as_the_worker_does())
        ended = listing(client)["run"]
        assert (ended["state"], ended["done"], ended["out"]) == ("complete", total, 0)
    finally:
        client.close()


def test_a_model_with_a_lane_of_its_own_waits_for_it_in_a_sandbox_too(
    world: Any,  # noqa: F811
) -> None:
    with world.sessions.begin() as session:
        account = ProviderAccount(
            name="claude one",
            provider="claude",
            state="ready",
            credential_generation=1,
            max_concurrent=3,
            # "This model, one at a time", on an account that serves three sandboxes.
            model_lanes={"Opus": 1},
        )
        session.add(account)

    def question(model: str) -> Any:
        run = world.runs.start_question(
            provider="claude", model=model, system="You sort.", prompt="The record.", title="Q"
        )
        return world.runs.work_of(run).step_id

    first, second, other = question("opus"), question("opus"), question("haiku")
    assert world.runs.lease(first) is not None
    world.runs.step_started(first, None)
    # The account has room for two more, the model's lane for none: the second call to
    # that model waits, and a call to another model that joined after it does not.
    assert world.runs.lease(second) is None
    assert world.runs.lease(other) is not None
    world.runs.step_started(other, None)
    assert world.runs.lease(second) is None
    (lane,) = [row for row in calls.listing(world.sessions)["lanes"] if row["name"] == "claude one"]
    assert (lane["width"], lane["out"], lane["model_lanes"]) == (3, 2, {"Opus": 1})
    # The first comes back, and the lane of the model has room again.
    world.runs.step_finished(first, state="succeeded", outcome="answered", detail=None)
    assert world.runs.lease(second) is not None
