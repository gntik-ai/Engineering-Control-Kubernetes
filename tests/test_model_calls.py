"""Every call to a model leaves a ticket: who asked, whom, when it was sent and came
back."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select

from engineering_control.db.models import ModelCall, ProviderAccount, SandboxRun, SandboxStep
from engineering_control.models import calls
from engineering_control.models.providers import BY_KEY
from engineering_control.models.service import Models, Question, _Held
from engineering_control.models.wire import Wire, WireError
from tests.test_dashboard_web import _authenticated_client
from tests.test_sandbox_delivery import world  # noqa: F401 - ``world`` is a fixture

ASKED = Question((("openai", "gpt"),), "Sort it.", "The record.", {"type": "object"})


def tickets(sessions: Any) -> list[ModelCall]:
    with sessions() as db:
        return list(db.scalars(select(ModelCall).order_by(ModelCall.joined_at)))


def test_who_asks_is_kept_for_the_task_that_asks_and_what_it_starts() -> None:
    assert calls.who() is None
    project, run = uuid4(), uuid4()

    async def inside() -> list[calls.Who | None]:
        seen: list[calls.Who | None] = []

        async def later() -> None:
            seen.append(calls.who())

        with calls.asking("coverage", project=project, run=run, about="verify"):
            # A name given further in does not replace the one further out.
            with calls.asking("review_budget"):
                seen.append(calls.who())
            task = asyncio.create_task(later())
        seen.append(calls.who())
        await task
        return seen

    first, after, started = asyncio.run(inside())
    assert first == calls.Who("coverage", project, run, "verify") == started
    assert after is None
    assert calls.Who.of(first.as_data()) == first
    assert calls.Who.of({"about": "nobody"}) is None and calls.Who.of(None) is None


def test_a_question_to_an_api_account_leaves_a_ticket(world: Any) -> None:  # noqa: F811
    models = Models(world.sessions, b"k" * 32)
    account = uuid4()
    held = _Held(account, "A key", BY_KEY["openai"], "https://api", "key", {})
    answers: list[Any] = [
        Wire("{}", "gpt", 120, 30, 0),
        WireError("busy", "The provider is busy."),
    ]

    async def answer(*_given: Any, **_more: Any) -> Wire:
        said = answers.pop(0)
        if isinstance(said, Exception):
            raise said
        return said

    models._call = answer  # type: ignore[method-assign]

    async def ask() -> None:
        with calls.asking("connection_review", run=uuid4(), about="batch 3"):
            await models._patient(held, "gpt", ASKED, "p")
            with pytest.raises(WireError):
                await models._patient(held, "gpt", ASKED, "p", retry=False)
        # Nobody named: the call is made all the same, and its ticket says so.
        answers.append(Wire("{}", "gpt", 1, 1, 0))
        await models._patient(held, "gpt", ASKED, "p")

    asyncio.run(ask())
    done, busy, unnamed = tickets(world.sessions)
    assert (done.door, done.state, done.provider, done.model) == (
        "question",
        "done",
        "openai",
        "gpt",
    )
    assert (done.account_id, done.workflow, done.about, done.tokens) == (
        account,
        "connection_review",
        "batch 3",
        150,
    )
    assert done.sent_at >= done.joined_at and done.ended_at is not None
    assert (busy.state, busy.outcome, busy.tokens) == ("failed", "busy", None)
    assert (unnamed.workflow, unnamed.state) == ("", "done")
    # A call whose ticket cannot be written is not sent: nothing asks a model without one.
    nowhere = Models(None, b"k" * 32)  # type: ignore[arg-type]
    nowhere._call = answer  # type: ignore[method-assign]
    answers.append(Wire("{}", "gpt", 1, 1, 0))
    with pytest.raises(WireError) as refused:
        asyncio.run(nowhere._patient(held, "gpt", ASKED, "p"))
    assert refused.value.kind == "busy" and len(answers) == 1


def test_a_step_that_takes_an_account_leaves_a_ticket_and_says_how_long_it_waited(
    world: Any,  # noqa: F811
) -> None:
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
        account_id = account.id
    asked = calls.Who("coverage", uuid4(), uuid4(), "judge")

    def question() -> Any:
        run = world.runs.start_question(
            provider="claude",
            model="haiku",
            system="You sort.",
            prompt="The record.",
            title="Q",
            who=asked.as_data(),
        )
        return run, world.runs.work_of(run).step_id

    _one, first = question()
    _two, second = question()
    assert world.runs.lease(first) is not None
    world.runs.step_started(first, None)
    # The account takes one at a time: the second waits, and its ticket says since when.
    assert world.runs.lease(second) is None and world.runs.lease(second) is None
    out, waiting = tickets(world.sessions)
    assert (out.door, out.state, out.account_id, out.model) == ("step", "out", account_id, "haiku")
    assert (out.workflow, out.project_id, out.run_id, out.about) == (
        "coverage",
        asked.project,
        asked.run,
        "judge",
    )
    assert (waiting.state, waiting.account_id, waiting.sent_at) == ("waiting", None, None)

    shown = calls.listing(world.sessions)
    lane = next(lane for lane in shown["lanes"] if lane["id"] == str(account_id))
    assert (lane["kind"], lane["width"], lane["out"], lane["most_at_once"]) == (
        "subscription",
        1,
        1,
        1,
    )
    unsent = next(lane for lane in shown["lanes"] if lane["kind"] == "waiting")
    assert (unsent["provider"], unsent["waiting"]) == ("claude", 1)
    assert [entry["state"] for entry in shown["open"]] == ["out", "waiting"]
    assert shown["holding"] is True and shown["unnamed"] == 0

    # The first comes back: its ticket is closed, and the second is sent.
    world.runs.step_finished(first, state="succeeded", outcome="answered", detail=None)
    assert world.runs.lease(second) is not None
    done, sent = tickets(world.sessions)
    assert (done.state, done.outcome, done.ended_at is not None) == ("done", "", True)
    assert (sent.state, sent.account_id) == ("out", account_id)
    assert sent.sent_at is not None and sent.sent_at >= sent.joined_at
    world.runs.step_finished(second, state="failed", outcome="sign_in_required", detail="No.")
    assert [(t.state, t.outcome) for t in tickets(world.sessions)] == [
        ("done", ""),
        ("failed", "sign_in_required"),
    ]
    shown = calls.listing(world.sessions)
    lane = next(lane for lane in shown["lanes"] if lane["id"] == str(account_id))
    assert (lane["calls"], lane["failed"], lane["out"], lane["most_at_once"]) == (2, 1, 0, 1)
    assert shown["open"] == [] and len(shown["recent"]) == 2


def test_an_account_with_room_goes_to_the_call_that_joined_the_line_first(
    world: Any,  # noqa: F811
) -> None:
    with world.sessions.begin() as session:
        account = ProviderAccount(
            name="claude one",
            provider="claude",
            state="ready",
            credential_generation=1,
            max_concurrent=1,
        )
        other = ProviderAccount(
            name="codex one", provider="chatgpt", state="ready", credential_generation=1
        )
        session.add_all([account, other])
        session.flush()
        account_id = account.id

    def question(provider: str = "claude") -> Any:
        run = world.runs.start_question(
            provider=provider, model="m", system="s", prompt="p", title="Q"
        )
        return world.runs.work_of(run).step_id

    first, second, third, fourth = question(), question(), question(), question()
    assert world.runs.lease(first) is not None
    world.runs.step_started(first, None)
    # Asked for in another order than they came: the line keeps the order they joined.
    for step in (second, third, fourth):
        assert world.runs.lease(step) is None
    world.runs.step_finished(first, state="succeeded", outcome="answered", detail=None)
    assert world.runs.lease(fourth) is None and world.runs.lease(third) is None
    assert world.runs.lease(second) is not None
    world.runs.step_started(second, None)
    # A call to another subscription is in another lane, and waits behind none of them.
    assert world.runs.lease(question("chatgpt")) is not None
    world.runs.step_finished(second, state="succeeded", outcome="answered", detail=None)

    # A call nobody asks for any more holds no place: the next one is not kept waiting.
    with world.sessions.begin() as session:
        gone = session.scalars(select(ModelCall).where(ModelCall.step_id == third)).one()
        gone.seen_at = datetime.now(UTC) - calls.ASKS_WITHIN - timedelta(seconds=5)
    assert world.runs.lease(fourth) is not None
    world.runs.step_started(fourth, None)
    # It is still in the line, and has its turn when it asks again, before one that
    # joined after it.
    fifth = question()
    assert world.runs.lease(third) is None, "the account takes one at a time"
    world.runs.step_finished(fourth, state="succeeded", outcome="answered", detail=None)
    assert world.runs.lease(fifth) is None
    assert world.runs.lease(third) is not None
    world.runs.step_started(third, None)

    # A step that names its account is the administrator trying it: it waits for the
    # account to have room, and behind no call of the line.
    with world.sessions.begin() as session:
        run = SandboxRun(kind="test", state="running", title="t", cancel_requested=False, data={})
        session.add(run)
        session.flush()
        named = SandboxStep(
            run_id=run.id,
            position=1,
            name="agent",
            state="pending",
            provider="claude",
            account_id=account_id,
            attempt=0,
        )
        session.add(named)
        session.flush()
        named_id = named.id
    assert world.runs.lease(named_id) is None and world.runs.lease(fifth) is None
    world.runs.step_finished(third, state="succeeded", outcome="answered", detail=None)
    assert world.runs.lease(named_id) is not None


def test_what_is_out_without_anything_behind_it_is_closed_and_old_tickets_go(
    world: Any,  # noqa: F811
) -> None:
    now = datetime.now(UTC)
    with world.sessions.begin() as session:
        for door, state, sent, joined in (
            # A step that is gone, a question that never came back, and one from long ago.
            ("step", "out", now, now),
            ("question", "out", now - timedelta(hours=3), now - timedelta(hours=3)),
            ("question", "done", now - timedelta(days=40), now - timedelta(days=40)),
            # A question that is out since a moment ago stays out.
            ("question", "out", now, now),
        ):
            session.add(
                ModelCall(
                    door=door,
                    provider="openai",
                    model="gpt",
                    state=state,
                    step_id=uuid4() if door == "step" else None,
                    joined_at=joined,
                    sent_at=sent,
                )
            )
    shown = calls.listing(world.sessions)
    assert [entry["state"] for entry in shown["open"]] == ["out"]
    assert sorted(t.state for t in tickets(world.sessions)) == ["lost", "lost", "out"]


def test_the_calls_are_served_to_the_console(tmp_path: Any) -> None:
    client, _repo = _authenticated_client(tmp_path)
    try:
        found = client.get("/api/dashboard/calls?hours=1")
        assert found.status_code == 200, found.text
        body = found.json()
        assert body["lanes"] == [] and body["open"] == [] and body["holding"] is True
        assert client.get("/api/dashboard/calls?hours=100000").json()["hours"] == 168
    finally:
        client.close()
