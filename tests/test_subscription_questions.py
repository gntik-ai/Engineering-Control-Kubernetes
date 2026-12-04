"""A review can ask a subscription beside an API account: the model that answers, judges
or writes can be one a signed-in subscription's client takes. A question to it is a run
of one step in a sandbox that holds that client and no tool; what it says is held to the
asked shape like any answer, and costs nothing more. A slow question does not hold the
other runs up."""

import asyncio
import json
from typing import Any
from uuid import UUID, uuid4

import pytest

from engineering_control.dashboard import parent_choice, review_flows
from engineering_control.db.models import ProviderAccount, SandboxRun, SandboxStep
from engineering_control.models import calls, subscriptions
from engineering_control.models.providers import family_of, maker
from engineering_control.models.service import ModelError, Models, Question
from engineering_control.sandbox import question
from engineering_control.sandbox.runs import QUESTION, StepWork
from tests.test_sandbox_delivery import world  # noqa: F401 - ``world`` is a fixture

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["place"],
    "properties": {"place": {"type": "string", "enum": ["old", "keep"]}},
}
ASKED = Question(
    choices=(("claude", "sonnet"),),
    system="You sort a record.",
    prompt='{"record":{"title":"Upgrade Knative"}}',
    schema=SCHEMA,
    max_tokens=500,
)


def test_a_subscriptions_client_is_given_the_question_and_no_tool() -> None:
    claude = question.job("claude", 3, "You sort.", "The record.", "sonnet")
    [agent] = claude["commands"]
    argv = agent["argv"]
    assert argv[:2] == ["claude", "--print"] and agent["stdin"] == "The record."
    assert argv[argv.index("--tools") + 1] == "", "no tool of its own"
    assert argv[argv.index("--system-prompt") + 1].startswith("You sort. You have no tools")
    assert argv[-2:] == ["--model", "sonnet"]
    codex = question.job("chatgpt", 1, "You sort.", "The record.", None)
    assert [command["name"] for command in codex["commands"]] == ["agent", "answer"]
    assert codex["commands"][0]["stdin"].startswith("You sort. You have no tools")
    assert codex["commands"][0]["stdin"].endswith("The record.")
    with pytest.raises(ValueError):
        question.job("anthropic", 1, "s", "p", None)

    # What the client finally said, and what it counted.
    result = {
        "type": "result",
        "result": '{"place":"old"}',
        "usage": {"input_tokens": 120, "output_tokens": 9},
    }
    said, used = question.said("claude", [{"name": "agent", "stdout": json.dumps(result)}])
    assert (said, used) == ('{"place":"old"}', {"input": 120, "output": 9})
    failed = {"type": "result", "is_error": True, "result": "limit"}
    assert question.said("claude", [{"name": "agent", "stdout": json.dumps(failed)}])[0] is None
    codex_said = question.said(
        "chatgpt", [{"name": "answer", "exit_code": 0, "stdout": ' {"place":"keep"}\n'}]
    )
    assert codex_said == ('{"place":"keep"}', {})


class Sandboxes:
    """The sandbox runs as far as a question goes: it answers after a few looks."""

    def __init__(self, answer: str | None, *, ready: bool = True, after: int = 2) -> None:
        self.answer, self.ready, self.after = answer, ready, after
        self.started: list[dict[str, Any]] = []
        self.looked = 0
        self.forgotten: list[UUID] = []
        self.cancelled: list[UUID] = []
        self.account = uuid4()

    def subscription_ready(self, provider: str) -> bool:
        return self.ready

    def start_question(self, **given: Any) -> UUID:
        self.started.append(given)
        return uuid4()

    def question_state(self, run_id: UUID) -> dict[str, Any]:
        self.looked += 1
        if self.looked < self.after:
            return {"state": "running", "outcome": None}
        if self.answer is None:
            return {
                "state": "failed",
                "outcome": "sign_in_required",
                "step_outcome": "sign_in_required",
                "detail": "The stored sign-in could not be used.",
            }
        return {
            "state": "succeeded",
            "outcome": "answered",
            "output": {"answer": self.answer, "usage": {"input": 100, "output": 20}},
            "account_id": self.account,
            "account": "claude one",
        }

    def forget_question(self, run_id: UUID) -> None:
        self.forgotten.append(run_id)

    def request_cancel(self, run_id: UUID) -> dict[str, Any]:
        self.cancelled.append(run_id)
        return {}


def test_the_model_client_asks_a_subscription_through_a_sandbox() -> None:
    models = Models(None, None)  # type: ignore[arg-type]
    # Nothing to start a sandbox with: it says so, and asks nobody.
    with pytest.raises(ModelError) as nowhere:
        asyncio.run(models.ask(ASKED))
    assert nowhere.value.label == "no_account"

    runs = Sandboxes('Here it is:\n{"place": "old"}')
    models.question_runs = runs
    monkey = pytest.MonkeyPatch()
    monkey.setattr(subscriptions, "POLL_SECONDS", 0.0)
    try:
        reply = asyncio.run(models.ask(ASKED))
    finally:
        monkey.undo()
    assert reply.data == {"place": "old"} and (reply.provider, reply.model) == (
        "claude",
        "sonnet",
    )
    assert (reply.account_id, reply.account) == (runs.account, "claude one")
    assert reply.usage == {"input": 100, "output": 20, "tokens": 120, "cost": 0.0}
    [started] = runs.started
    assert started["provider"] == "claude" and started["model"] == "sonnet"
    assert started["system"] == "You sort a record."
    # The shape is said after the question, as it is to any model.
    assert started["prompt"].startswith(ASKED.prompt) and "exactly this shape" in started["prompt"]
    assert len(runs.forgotten) == 1, "a question that ended leaves no run behind"

    async def ask(runs: Sandboxes, **more: Any) -> Any:
        return await subscriptions.ask(runs, "claude", "sonnet", "s", "p", SCHEMA, poll=0.0, **more)

    # An answer of another shape is not used; an account that cannot answer says so.
    for runs, label in (
        (Sandboxes('{"place": "elsewhere"}'), "invalid"),
        (Sandboxes("I cannot say."), "invalid"),
        (Sandboxes(None), "no_account"),
        (Sandboxes("{}", ready=False), "no_account"),
    ):
        with pytest.raises(subscriptions.Refused) as refused:
            asyncio.run(ask(runs))
        assert refused.value.label == label
        assert runs.started == [] if not runs.ready else len(runs.forgotten) == 1
    # One that does not come in time is stopped, and its run does not stay.
    slow = Sandboxes("{}", after=10**6)
    with pytest.raises(subscriptions.Refused) as late:
        asyncio.run(ask(slow, wait=0.0))
    assert late.value.label == "busy" and len(slow.cancelled) == 1 and len(slow.forgotten) == 1


class Line(Sandboxes):
    """A question that waits in the line for a while before it is given an account."""

    def __init__(self, answer: str | None, *, sent_after: int, after: int) -> None:
        super().__init__(answer, after=after)
        self.sent_after = sent_after

    def question_state(self, run_id: UUID) -> dict[str, Any]:
        found = super().question_state(run_id)
        return {**found, "sent": self.looked >= self.sent_after}


def test_a_question_waits_its_turn_and_its_time_is_counted_from_when_it_is_sent(
    monkeypatch: Any,
) -> None:
    monkeypatch.setattr(subscriptions, "POLL_SECONDS", 0.01)

    def ask(runs: Any, *, wait: float = 0.15, patient: bool = False) -> Any:
        async def go() -> Any:
            with calls.asking("coverage", patient=patient):
                return await subscriptions.ask(
                    runs,
                    "claude",
                    "sonnet",
                    "You sort.",
                    "The record.",
                    SCHEMA,
                    wait=wait,
                    poll=0.01,
                )

        return asyncio.run(go())

    # In the line for longer than a call may take, then answered soon after it is sent:
    # the wait for its turn is not held against it.
    waited = Line('{"place": "old"}', sent_after=40, after=45)
    found = ask(waited, patient=True)
    assert found["data"] == {"place": "old"} and waited.cancelled == []
    assert found["seconds"] < 0.15, "counted from when it was sent"

    # Sent, and no answer within the time a call may take: that is the call's failure.
    slow = Line('{"place": "old"}', sent_after=1, after=10_000)
    with pytest.raises(subscriptions.Refused) as late:
        ask(slow, patient=True)
    assert late.value.label == "busy" and "of being asked" in late.value.detail
    assert len(slow.cancelled) == 1

    # An asker that keeps a claim of its own waits in the line for a while only, and
    # is told to ask again; one that is patient is not.
    monkeypatch.setattr(calls, "IMPATIENT_STEP_SECONDS", 0.1)
    never = Line('{"place": "old"}', sent_after=10_000, after=10_000)
    with pytest.raises(subscriptions.Refused) as full:
        ask(never)
    assert full.value.label == "busy" and "other calls were in front" in full.value.detail
    assert len(never.cancelled) == 1
    patient = Line('{"place": "old"}', sent_after=30, after=32)
    assert ask(patient, patient=True)["data"] == {"place": "old"}

    # The subscription is signed out while the question waits: it has no turn to wait for.
    monkeypatch.setattr(subscriptions, "READY_EVERY", 0.0)
    signed_out = Line('{"place": "old"}', sent_after=10_000, after=10_000)

    def ready(provider: str) -> bool:
        return signed_out.looked < 3

    signed_out.subscription_ready = ready  # type: ignore[method-assign]
    with pytest.raises(subscriptions.Refused) as nobody:
        ask(signed_out, patient=True)
    assert nobody.value.label == "no_account" and len(signed_out.cancelled) == 1

    # Whoever asked gives up: the question leaves the line.
    given_up = Line('{"place": "old"}', sent_after=10_000, after=10_000)

    async def stop() -> None:
        with calls.asking("coverage", patient=True):
            task = asyncio.create_task(
                subscriptions.ask(
                    given_up, "claude", "sonnet", "You sort.", "The record.", SCHEMA, poll=0.01
                )
            )
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(stop())
    assert len(given_up.cancelled) == 1
    # Who asked went with every question, for its ticket.
    assert given_up.started[0]["who"] == {"workflow": "coverage"}


def test_a_question_is_a_run_of_its_own_kind_and_no_work(world: Any) -> None:  # noqa: F811
    assert not world.runs.subscription_ready("claude")
    with world.sessions.begin() as session:
        session.add(
            ProviderAccount(
                name="claude one", provider="claude", state="ready", credential_generation=1
            )
        )
        session.add(
            ProviderAccount(
                name="An API key", provider="anthropic", state="ready", sealed_key="sealed"
            )
        )
    assert world.runs.subscription_ready("claude") and not world.runs.subscription_ready("chatgpt")
    run = world.runs.start_question(
        provider="claude", model="sonnet", system="You sort.", prompt="The record.", title="Q"
    )
    with world.sessions() as session:
        kept = session.get(SandboxRun, run)
        assert kept.kind == QUESTION and kept.data["prompt"] == "The record."
        [step] = session.query(SandboxStep).filter_by(run_id=run).all()
        assert (step.name, step.provider, step.state) == ("answer", "claude", "pending")
    # It is not listed with the runs, and not counted as work under way.
    assert world.runs.listing()["items"] == [] and world.runs.under_way()["total"] == 0
    assert world.runs.question_state(run)["state"] == "queued"
    world.runs.forget_question(run)
    assert world.runs.question_state(run)["state"] == "queued", "one under way is not dropped"
    with world.sessions.begin() as session:
        kept = session.get(SandboxRun, run)
        kept.state, kept.outcome = "succeeded", "answered"
        step = session.query(SandboxStep).filter_by(run_id=run).one()
        step.output = {"answer": "{}", "usage": {}}
    assert world.runs.question_state(run)["output"] == {"answer": "{}", "usage": {}}
    world.runs.forget_question(run)
    assert world.runs.question_state(run)["outcome"] == "gone"

    # The models a review can ask now hold those the subscription's client takes, made
    # by the company whose client it is, and of its family.
    with world.sessions() as session:
        offered = review_flows.model_choices(session)
    assert {"provider": "claude", "model": "sonnet"} in offered
    assert not [entry for entry in offered if entry["provider"] == "chatgpt"]
    assert (maker("claude", "sonnet"), maker("chatgpt", "gpt-6-luna")) == ("anthropic", "openai")
    assert family_of("claude", "sonnet") == family_of("anthropic", "claude-sonnet-5-5")
    assert family_of("claude", "sonnet") != family_of("chatgpt", "gpt-6-luna")


def test_the_flow_of_a_question_keeps_the_answer(world: Any) -> None:  # noqa: F811
    flow = question.Asked()
    item = StepWork.__new__(StepWork)
    object.__setattr__(item, "provider", "claude")
    object.__setattr__(item, "input", {})
    object.__setattr__(item, "run_data", {"provider": "claude", "system": "s", "prompt": "p"})
    result = {"type": "result", "result": '{"place":"old"}', "usage": {"input_tokens": 5}}
    done = asyncio.run(
        flow.conclude(item, [{"name": "agent", "exit_code": 0, "stdout": json.dumps(result)}], "")
    )
    assert done.verdict.succeeded and done.verdict.outcome == "answered"
    assert done.output == {"answer": '{"place":"old"}', "usage": {"input": 5}}
    nothing = asyncio.run(flow.conclude(item, None, ""))
    assert not nothing.verdict.succeeded and nothing.verdict.outcome == "no_result"


def test_a_slow_question_does_not_hold_the_other_runs_up(monkeypatch: Any) -> None:
    """The run stays claimed while its subscription is asked; the worker goes on."""
    release = asyncio.Event()
    settled: list[str] = []

    class Slow:
        async def ask(self, asked: Question, *, retry: bool) -> Any:
            await release.wait()
            raise ModelError("refused", "No answer.")

    call = parent_choice._Call(uuid4(), uuid4(), uuid4(), ASKED, 0)
    monkeypatch.setattr(parent_choice, "_prepare", lambda sessions: call)
    monkeypatch.setattr(parent_choice, "_admit", lambda sessions, call: True)
    monkeypatch.setattr(
        parent_choice, "_settle", lambda sessions, call, reply, label, detail: settled.append(label)
    )

    async def go() -> None:
        assert await parent_choice.tick(None, Slow()) is True  # type: ignore[arg-type]
        assert settled == [] and len(parent_choice._SLOW) == 1, "asked in the background"
        release.set()
        await asyncio.gather(*parent_choice._SLOW)
        assert settled == ["refused"]

    asyncio.run(go())


def test_a_runs_own_step_may_ask_a_subscription_too() -> None:
    """A step of a run that asks a model is asked by the launcher's own model client. A
    project may name a subscription's model for it: its question is a sandbox run the
    same launcher starts."""
    from engineering_control.sandbox.launcher import Launcher

    runs = Sandboxes("{}")
    models = Models(None, None)  # type: ignore[arg-type]
    launcher = Launcher(runs, None, None, models=models)  # type: ignore[arg-type]
    assert launcher.models is models and models.question_runs is runs
    # One that was given where its questions go keeps it.
    other = Sandboxes("{}")
    Launcher(other, None, None, models=models)  # type: ignore[arg-type]
    assert models.question_runs is runs
