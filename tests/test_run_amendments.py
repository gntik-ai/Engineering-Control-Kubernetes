"""Changing a flow while it runs: what is changed for one run is applied to the flow the
run started with, checked like a flow that is saved, followed from the run's next step
on, seen on its page and taken back."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from engineering_control.dashboard.project_records import ProjectInvalid
from engineering_control.db.models import SandboxRun, SandboxStep
from engineering_control.engine import amend, parts, routing, validate
from engineering_control.engine.builtin import BUILTIN
from engineering_control.engine.document import parse
from tests.test_fix_bug import _to_bugs
from tests.test_model_edits import stage  # noqa: F401 - a fixture
from tests.test_sandbox_delivery import (  # noqa: F401 - ``world`` is a fixture
    _implemented,
    _prepared,
    _reviewed,
    _verified,
    world,
)

WHY = "The suite was green on this commit an hour ago."


def _flow(key: str) -> Any:
    document, wrong, _origin = parts.expand(BUILTIN[key])
    assert not wrong
    return document


def _refused(document: Any, kind: str, step: str | None, value: dict[str, Any]) -> str:
    with pytest.raises(amend.Refused) as refused:
        amend.check(document, amend.apply_one(document, kind, step, value))
    return refused.value.rule


def _pod(world: Any) -> str:  # noqa: F811
    return str(world.fake.only_pod()["metadata"]["labels"]["engineering-control/step"])


# --- what is fixed ------------------------------------------------------------------------


def test_an_amendment_is_made_on_the_flow_the_run_started_with() -> None:
    flow = _flow("fix-bug-weighed")
    # A task passed: what led to it leads where it leads when all is well.
    passed = amend.apply_one(flow, amend.SKIP, "suspects", {})
    assert passed.node("staging").next == {
        way: ("reproduce" if to == "suspects" else to)
        for way, to in flow.node("staging").next.items()
    }
    assert passed.node("suspects") is not None and validate.errors(passed) == []
    # A setting of a task, and the run's rounds.
    slower = amend.apply_one(flow, amend.SET, "fix", {"minutes": 20})
    assert (
        slower.node("fix").params["minutes"] == 20
        and flow.node("fix").params != slower.node("fix").params
    )
    assert amend.apply_one(flow, amend.ROUNDS, None, {"rounds": 2}).budgets["rounds"] == 2
    # A task put before another: whatever led there leads to it, and it leads on.
    put = amend.apply_one(flow, amend.BEFORE, "fix", {"id": "again", "task": "check.tests"})
    assert set(put.node("again").next.values()) == {"fix"}
    assert "fix" not in {
        to for node in put.nodes if node.id != "again" for to in node.next.values()
    }
    # It reads as a flow like any other, and the flow it was made on is as it was.
    assert parse(put.as_dict()).as_dict() == put.as_dict()
    assert flow.node("again") is None
    # Several, in the order they were made.
    both = amend.apply(
        flow,
        [
            {"kind": "skip", "step": "suspects", "value": None},
            {"kind": "note", "step": None, "value": None},
            {"kind": "set", "step": "fix", "value": {"minutes": 20}},
            {"kind": "back", "step": "fix", "value": None},
        ],
    )
    assert (
        both.node("fix").params["minutes"] == 20
        and both.node("staging").next == passed.node("staging").next
    )


def test_what_holds_for_every_flow_cannot_be_amended_away() -> None:
    for key in ("deliver-issue", "fix-bug", "fix-bug-weighed"):
        flow = _flow(key)
        # The reader of the other subscription, the tests, the scan, the decision.
        assert _refused(flow, amend.SKIP, "scan", {}) == "publish_scanned"
        assert _refused(flow, amend.SKIP, "verify", {}) == "collect_after_tests"
        assert _refused(flow, amend.SKIP, "reread", {}) == "publish_reviewed"
        assert _refused(flow, amend.SKIP, "approve", {}) == "needs"
        assert _refused(flow, amend.SKIP, "push", {}) == "publish_decided"
        # The limits of time and of rounds.
        assert _refused(flow, amend.SET, "repair", {"minutes": 300}) == "setting"
        assert _refused(flow, amend.ROUNDS, None, {"rounds": 99}) == "budget"
        for minutes in (5, 1441, True, "600", None):
            assert _refused(flow, amend.TIME, None, {"minutes": minutes}) == "budget"
        # Nothing but what one run may have of its own, and only of tasks it has.
        assert _refused(flow, amend.SET, "repair", {"providers": ["claude"]}) == "setting"
        assert _refused(flow, amend.SET, "verify", {"minutes": 10}) == "setting"
        assert _refused(flow, amend.SKIP, "nowhere", {}) == "task"
        assert (
            _refused(flow, amend.BEFORE, "repair", {"id": "repair", "task": "check.tests"})
            == "task"
        )
        assert _refused(flow, amend.BEFORE, "repair", {"id": "ask", "task": "no.such"}) == "task"
        # What the platform does itself comes after the sandboxes' tasks, also for one run.
        assert _refused(flow, amend.BEFORE, "publish", {"id": "more", "task": "check.secrets"}) == (
            "platform_last"
        )
    assert _refused(_flow("deliver-issue"), amend.SKIP, "review", {}) == "publish_reviewed"
    with pytest.raises(amend.Refused, match="sent back to one that is"):
        amend.back_to(_flow("deliver-issue"), "publish")


def test_what_the_supervisor_changes_by_itself_stays_within_the_flow() -> None:
    flow = _flow("deliver-issue")
    gives = flow.node("repair").params.get("minutes", 50)

    def beyond(kind: str, step: str | None, value: dict[str, Any]) -> str | None:
        return amend.beyond(flow, flow, kind, step, value)

    assert beyond(amend.SET, "repair", {"instruction": "Keep the public interface."}) is None
    assert beyond(amend.SET, "repair", {"minutes": gives}) is None
    assert beyond(amend.SET, "repair", {"minutes": gives + 1}) == (
        "More minutes than the flow gives this task."
    )
    assert beyond(amend.ROUNDS, None, {"rounds": 1}) is None
    assert beyond(amend.ROUNDS, None, {"rounds": 5}) == "More rounds than the run's flow gives it."
    assert beyond(amend.TIME, None, {"minutes": 480}) is None
    assert beyond(amend.TIME, None, {"minutes": 600}) == "More time than the run's flow gives it."
    assert "other than the one the flow gives" in str(
        beyond(amend.SET, "repair", {"models": {"claude": {"model": "another-model"}}})
    )
    for kind in amend.STRUCTURE:
        assert beyond(kind, "repair", {}) == "Which steps a run takes is yours to say."


# --- a run that follows what was changed for it -----------------------------------------------


@pytest.mark.asyncio
async def test_a_run_follows_its_flow_with_what_was_changed_for_it(world: Any) -> None:  # noqa: F811
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    run_id = UUID(run["id"])
    before = world.runs.flow_of(run_id)["document"]

    def amend_run(kind: str, step: str | None, **value: Any) -> dict[str, Any]:
        return world.runs.amend(
            run_id, kind=kind, step=step, value=value, by="administrator", why=WHY
        )

    with pytest.raises(Exception, match="Say why"):
        world.runs.amend(run_id, kind="skip", step="tests", value={}, by="administrator", why="x")
    # The step that is next already keeps its place; the ones after it can be changed.
    with pytest.raises(Exception, match="Refused by the rule under_way: prepare is the run's next"):
        amend_run("skip", "prepare")
    skipped = amend_run("skip", "tests")
    assert (skipped["kind"], skipped["text"], skipped["why"]) == ("skip", "tests is passed.", WHY)
    slower = amend_run("set", "implement", minutes=20)
    with pytest.raises(Exception, match="Refused by the rule publish_reviewed"):
        amend_run("skip", "review")
    with pytest.raises(Exception, match="Refused by the rule setting"):
        amend_run("set", "implement", minutes=300)
    # The flow is as it was; the run carries what it follows, and its page draws that.
    carried = world.runs.flow_of(run_id)["document"]
    tasks = {task["id"]: task for task in carried["tasks"]}
    assert (
        tasks["install"]["next"]["ok"] == "implement"
        and tasks["implement"]["with"]["minutes"] == 20
    )
    shown = world.run(run["id"])["data"]
    assert "flow_document" not in shown and "flow_unamended" not in shown

    await world.launcher.tick()
    assert _pod(world) == "prepare"
    # A step that is under way ends as it began.
    with pytest.raises(Exception, match="Refused by the rule under_way: prepare is under way"):
        amend_run("skip", "prepare")
    world.fake.finish(_prepared())
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "install"
    world.fake.finish(_prepared())
    await world.launcher.tick()
    await world.launcher.tick()
    # The tests before any change were passed, and the implementer has twenty minutes.
    assert _pod(world) == "implement"
    assert world.job()["commands"][0]["timeout"] == 20 * 60
    made = {row["id"]: row for row in world.runs.amendments(run_id)["made"]}
    assert made[slower["id"]]["used_position"] == 3 and made[skipped["id"]]["used_position"] is None

    # Sent back: once, when the step under way has ended, as a round.
    back = amend_run("back", "implement")
    with pytest.raises(Exception, match="sent back already"):
        amend_run("back", "implement")
    world.fake.finish(_implemented())
    await world.launcher.tick()
    await world.launcher.tick()
    after = world.run(run["id"])
    assert [step["name"] for step in after["steps"]] == [
        "prepare",
        "install",
        "implement",
        "implement",
    ]
    assert after["steps"][-1]["input"]["round"] == 2 and after["data"]["send_back"] is None
    with pytest.raises(Exception, match="went back already"):
        world.runs.take_back_amendment(run_id, UUID(back["id"]))
    events = [event["kind"] for event in world.runs.amendments(run_id)["made"]]
    assert events == ["skip", "set", "back"]

    # Taken back: the run follows its flow without it from its next step on.
    with pytest.raises(Exception, match="implement is under way"):
        world.runs.take_back_amendment(run_id, UUID(slower["id"]))
    taken = world.runs.take_back_amendment(run_id, UUID(skipped["id"]))
    assert taken["taken_back_at"] is not None
    tasks = {task["id"]: task for task in world.runs.flow_of(run_id)["document"]["tasks"]}
    assert tasks["install"]["next"]["ok"] == "tests" and tasks["implement"]["with"]["minutes"] == 20
    world.fake.finish(_implemented())
    await world.launcher.tick()
    world.runs.take_back_amendment(run_id, UUID(slower["id"]))
    # Nothing is changed any more: the run follows the version it started with.
    assert world.runs.flow_of(run_id)["document"] == before
    world.runs.request_cancel(run_id)
    await world.launcher.tick()
    await world.launcher.tick()
    with pytest.raises(Exception, match="The run has ended"):
        amend_run("rounds", None, rounds=2)
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_run_sent_back_goes_back_even_when_the_step_under_way_fails(world: Any) -> None:  # noqa: F811
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    run_id = UUID(run["id"])
    await world.step("prepare", _prepared())
    await world.step("implement", _implemented())
    await world.step("review", _reviewed())
    # The change is sent back while its scan is under way; the scan finds a credential.
    log = _verified(0, 0, secrets=23)
    await world.launcher.tick()
    assert _pod(world) == "verify"
    world.fake.finish(log)
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "scan"
    world.runs.amend(run_id, kind="back", step="implement", value={}, by="administrator", why=WHY)
    world.fake.finish(log)
    await world.launcher.tick()
    await world.launcher.tick()
    after = world.run(run["id"])
    # It is not ended by the scan: it goes back to implement, as a round, once.
    assert after["state"] != "failed"
    assert after["steps"][-2]["outcome"] == "secret_found"
    assert after["steps"][-1]["name"] == "implement"
    assert after["steps"][-1]["input"]["round"] == 2 and after["data"]["send_back"] is None
    # Without a send-back the same scan ends the run, as before.
    await world.step("implement", _implemented())
    await world.step("review", _reviewed())
    await world.step("verify", _verified(0, 0, secrets=23))
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "secret_found")
    await world.github.aclose()


def test_only_the_administrator_grants_rounds_beyond_the_ceiling() -> None:
    flow = amend.apply_one(_flow("deliver-issue"), amend.ROUNDS, None, {"rounds": 5})
    assert routing.rounds_allowed(flow, {}) == 5
    assert routing.rounds_allowed(flow, {"rounds_granted": 5}) == 10
    # What a run's record holds is read with care: never more than five, never fewer.
    for odd in (9, -3, True, "2", None):
        assert routing.rounds_allowed(flow, {"rounds_granted": odd}) == (10 if odd == 9 else 5)

    def refused(by: str, more: Any, allowed: int, had: int) -> str:
        with pytest.raises(amend.Refused) as said:
            amend.granted({"more": more}, by=by, allowed=allowed, had=had)
        assert said.value.rule == "grant"
        return said.value.text

    assert amend.granted({"more": 3}, by="administrator", allowed=5, had=0) == 3
    assert amend.granted({"more": 1}, by="administrator", allowed=7, had=2) == 3
    assert amend.granted({"more": 1}, by="administrator", allowed=8, had=3) == 4
    assert "administrator's to grant" in refused("supervisor", 1, 5, 0)
    assert "administrator's to grant" in refused("platform", 1, 5, 0)
    assert "at most 5" in refused("administrator", 6, 5, 0)
    assert "at most 5" in refused("administrator", 1, 10, 5)
    assert "raise its rounds first" in refused("administrator", 1, 3, 0)
    for odd in (0, -1, True, "1", None, 1.0):
        assert "whole number" in refused("administrator", odd, 5, 0)


@pytest.mark.asyncio
async def test_a_granted_run_goes_on_past_the_ceiling_and_is_read_every_time(world: Any) -> None:  # noqa: F811
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    run_id = UUID(run["id"])

    def give(by: str, **change: Any) -> Any:
        return world.runs.amend(run_id, step=None, by=by, why=WHY, **change)

    with pytest.raises(ProjectInvalid, match="raise its rounds first"):
        give("administrator", kind="grant", value={"more": 1})
    give("administrator", kind="rounds", value={"rounds": 5})
    with pytest.raises(ProjectInvalid, match="administrator's to grant"):
        give("supervisor", kind="grant", value={"more": 1})
    first = give("administrator", kind="grant", value={"more": 5})
    assert first["text"] == "The run is granted 5 rounds beyond the ceiling."
    assert world.runs.amendments(run_id)["rounds_allowed"] == 10
    with pytest.raises(ProjectInvalid, match="at most 5"):
        give("administrator", kind="grant", value={"more": 1})
    # Taken back it is gone; one round is granted instead.
    world.runs.take_back_amendment(run_id, UUID(first["id"]))
    assert world.runs.amendments(run_id)["rounds_allowed"] == 5
    give("administrator", kind="grant", value={"more": 1})
    assert world.runs.amendments(run_id)["rounds_allowed"] == 6

    asked = {
        "decision": "REQUEST_CHANGES",
        "summary": "The expiry is compared in the wrong unit.",
        "findings": [
            {"severity": "major", "file": "src/session.ts", "description": "Use seconds."}
        ],
    }
    await world.step("prepare", _prepared())
    for number in range(1, 7):
        assert world.run(run["id"])["steps"][-1]["input"]["round"] == number
        await world.step("implement", _implemented())
        await world.step("review", _reviewed(asked))
    # The sixth round was the granted one: its reading asked for changes, and that ends it.
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "changes_requested")
    assert [step["name"] for step in ended["steps"]].count("review") == 6
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_run_of_each_type_takes_a_note_a_setting_and_a_passed_step(stage: Any) -> None:  # noqa: F811
    delivered = stage.runs.start_item(stage.item_id, toolchain=stage.toolchain)
    assert delivered["data"]["flow"]["key"] == "deliver-issue"
    stage.runs.request_cancel(UUID(delivered["id"]))
    await stage.launcher.tick()
    _to_bugs(stage)
    fixed = stage.runs.start_item(stage.item_id, toolchain=stage.toolchain)
    assert fixed["data"]["flow"]["key"] == "fix-bug"
    for run, task in ((delivered, None), (fixed, "fix")):
        run_id = UUID(run["id"])
        if task is None:
            with pytest.raises(Exception, match="The run has ended"):
                stage.runs.amend(
                    run_id, kind="skip", step="tests", value={}, by="administrator", why=WHY
                )
            continue
        note = stage.runs.add_note(run_id, text="Start at the sign-out path.", by="administrator")
        setting = stage.runs.amend(
            run_id, kind="set", step=task, value={"minutes": 15}, by="administrator", why=WHY
        )
        passed = stage.runs.amend(
            run_id, kind="skip", step="tests", value={}, by="administrator", why=WHY
        )
        with pytest.raises(Exception) as refused:
            stage.runs.amend(
                run_id, kind="skip", step="scan", value={}, by="administrator", why=WHY
            )
        assert "Refused by the rule publish_scanned" in str(refused.value)
        assert "was not scanned for secrets" in str(refused.value)
        said = stage.runs.amendments(run_id)
        assert [row["id"] for row in said["made"]] == [setting["id"], passed["id"]]
        assert [row["id"] for row in stage.runs.notes(run_id)] == [note["id"]]
        of = {found["id"]: found for found in said["tasks"]}
        assert of[task]["settings"]["minutes"] == 15 and of["prepare"]["next"] is True
        kinds = [event.kind for event in _feed(stage, run_id)]
        assert kinds.count("amended") == 2


async def test_a_run_at_the_platforms_own_task_is_not_sent_back_unseen(world: Any) -> None:  # noqa: F811
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    run_id = UUID(run["id"])
    # As a run stands while GitHub's checks are waited for: its steps have all ended.
    with world.sessions.begin() as session:
        for step in session.scalars(select(SandboxStep).where(SandboxStep.run_id == run_id)):
            step.state = "succeeded"
        row = session.get(SandboxRun, run_id)
        row.data = {**(row.data or {}), "at": "checks"}
    # Accepted, it would never begin, and the pull request would be merged all the same.
    with pytest.raises(Exception, match="Refused by the rule stands: the run stands at checks"):
        world.runs.amend(run_id, kind="back", step="review", value={}, by="supervisor", why=WHY)
    assert not world.run(run["id"])["data"].get("send_back")
    assert world.runs.amendments(run_id)["made"] == []
    # A note for a step the run cannot come to again is told to nobody.
    with pytest.raises(Exception, match="cannot come to review again from where it stands"):
        world.runs.add_note(
            run_id, text="Read the migration twice.", by="supervisor", step="review"
        )
    # One for the step that reads a repair, should a check fail, is kept.
    kept = world.runs.add_note(
        run_id, text="Read the migration twice.", by="supervisor", step="reread"
    )
    assert kept["step"] == "reread"
    await world.github.aclose()


def _feed(world: Any, run_id: UUID) -> list[Any]:  # noqa: F811
    from sqlalchemy import select

    from engineering_control.db.models import RunEvent

    with world.sessions() as session:
        return list(
            session.scalars(
                select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.created_at)
            )
        )


def test_a_step_whose_change_is_taken_back_gives_way_to_the_task_in_its_place(world: Any) -> None:  # noqa: F811
    from datetime import UTC, datetime, timedelta

    from engineering_control.db.models import KeptVolume

    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    run_id = UUID(run["id"])

    def put(name: str) -> dict[str, Any]:
        return world.runs.amend(
            run_id,
            kind="before",
            step="install",
            value={"id": name, "task": "check.tests"},
            by="supervisor",
            why=WHY,
        )

    first = put("extra")
    second = put("second")
    # As a take-up leaves a run: the step that was put in is next already.
    with world.sessions.begin() as session:
        for step in session.scalars(select(SandboxStep).where(SandboxStep.run_id == run_id)):
            step.state = "succeeded"
        session.add(
            SandboxStep(run_id=run_id, position=2, name="extra", state="pending", attempt=0)
        )
    world.runs.take_back_amendment(run_id, UUID(first["id"]))
    # It would begin a task the flow no longer has; the task in its place is next instead.
    with world.sessions() as session:
        pending = [
            step.name
            for step in session.scalars(
                select(SandboxStep).where(
                    SandboxStep.run_id == run_id, SandboxStep.state == "pending"
                )
            )
        ]
    assert pending == ["second"]

    # A run that failed at a task whose change was taken back is taken up in its place.
    with world.sessions.begin() as session:
        step = session.scalar(
            select(SandboxStep).where(SandboxStep.run_id == run_id, SandboxStep.state == "pending")
        )
        step.state, step.outcome, step.detail = "failed", "not_started", "no task"
        row = session.get(SandboxRun, run_id)
        row.state, row.finished_at = "failed", datetime.now(UTC)
        session.add(
            KeptVolume(
                claim=f"kept-{run_id.hex[:12]}",
                run_id=run_id,
                kept_until=datetime.now(UTC) + timedelta(hours=1),
            )
        )
    # Its own change was taken back while it ran, as the supervisor did on a live run.
    with world.sessions.begin() as session:
        session.get(SandboxRun, run_id).state = "running"
    world.runs.take_back_amendment(run_id, UUID(second["id"]))
    with world.sessions.begin() as session:
        session.get(SandboxRun, run_id).state = "failed"
    taken = world.runs.take_up(run_id, by="administrator")
    assert taken["outcome"] == "taken_up"
    with world.sessions() as session:
        last = session.scalar(
            select(SandboxStep)
            .where(SandboxStep.run_id == run_id)
            .order_by(SandboxStep.position.desc())
            .limit(1)
        )
        assert (last.name, last.state, last.provider) == ("install", "pending", None)


def test_an_agents_task_in_the_place_of_a_change_taken_back_has_a_subscription(
    world: Any,  # noqa: F811
) -> None:
    """As on a live run: what was put before an agent's task failed and was taken back,
    and the task in its place failed with "changing the code needs an account"."""
    from datetime import UTC, datetime, timedelta

    from engineering_control.db.models import KeptVolume

    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    run_id = UUID(run["id"])
    put = world.runs.amend(
        run_id,
        kind="before",
        step="implement",
        value={"id": "extra", "task": "check.tests"},
        by="supervisor",
        why=WHY,
    )
    with world.sessions.begin() as session:
        for step in session.scalars(select(SandboxStep).where(SandboxStep.run_id == run_id)):
            step.state = "succeeded"
        session.add(
            SandboxStep(run_id=run_id, position=9, name="extra", state="pending", attempt=0)
        )
        row = session.get(SandboxRun, run_id)
        row.data = {**(row.data or {}), "ran": {"implement": "chatgpt", "@writer": "chatgpt"}}

    def last() -> tuple[str, str, str | None]:
        with world.sessions() as session:
            step = session.scalar(
                select(SandboxStep)
                .where(SandboxStep.run_id == run_id)
                .order_by(SandboxStep.position.desc())
                .limit(1)
            )
            return step.name, step.state, step.provider

    world.runs.take_back_amendment(run_id, UUID(put["id"]))
    assert last() == ("implement", "pending", "chatgpt")

    # A run left without one by an earlier version is given one as it is taken up again.
    with world.sessions.begin() as session:
        step = session.scalar(
            select(SandboxStep).where(SandboxStep.run_id == run_id, SandboxStep.state == "pending")
        )
        step.state, step.outcome, step.provider = "failed", "not_started", None
        row = session.get(SandboxRun, run_id)
        row.state, row.finished_at = "failed", datetime.now(UTC)
        session.add(
            KeptVolume(
                claim=f"kept-{run_id.hex[:12]}",
                run_id=run_id,
                kept_until=datetime.now(UTC) + timedelta(hours=1),
            )
        )
    world.runs.take_up(run_id, by="administrator")
    assert last() == ("implement", "pending", "chatgpt")
