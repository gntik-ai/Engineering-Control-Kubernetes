"""The supervisor raises a limit of tokens or of money of a project's reviews by itself,
as the administrator said on 13 December 2026: where it is reached, at most doubled at a
time, never lowered, and the same limit twice within a day before the administrator is
asked."""

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select

from engineering_control.dashboard import review_settings
from engineering_control.db.models import (
    ProjectRecord,
    ProjectReviewBudget,
    ReviewSettings,
    WorkspaceModelUsage,
)
from engineering_control.supervisor import limits, standing
from tests.test_supervisor import world  # noqa: F401

PROJECT = "falcone-workflow"


def _spend(world: Any, dollars: float) -> None:  # noqa: F811
    with world.sessions.begin() as db:
        pid = db.scalars(select(ProjectRecord.id).where(ProjectRecord.name == PROJECT)).one()
        db.add(WorkspaceModelUsage(project_id=pid, usage={"cost": dollars, "workflow": "typing"}))
    review_settings.forget(pid)


def _limits(world: Any, run_id: Any, token: str) -> dict[str, dict[str, Any]]:  # noqa: F811
    text, error = world.call(run_id, token, "list_limits", project=PROJECT)
    assert not error, text
    return {entry["limit"]: entry for entry in json.loads(text)["limits"]}


def _raise(world: Any, run_id: Any, token: str, limit: str, to: Any) -> tuple[str, bool]:  # noqa: F811
    answer: tuple[str, bool] = world.call(
        run_id,
        token,
        "raise_limit",
        project=PROJECT,
        limit=limit,
        to=to,
        reason="The typing of new issues stands still at it.",
    )
    return answer


async def test_a_limit_of_money_that_is_reached_is_raised_and_not_before(world: Any) -> None:  # noqa: F811
    world.account("claude one", "claude")
    run_id, token = await world.running_turn()
    found = _limits(world, run_id, token)
    assert set(found) == set(limits.LIMITS)
    dollars = found["review_dollars"]
    assert (dollars["set_to"], dollars["used"], dollars["reached"]) == (3.0, 0.0, False)
    assert dollars["most"] is None and "not reached" in dollars["why_not"]
    # Not ahead of need.
    text, error = _raise(world, run_id, token, "review_dollars", 6)
    assert error and "It is not reached" in text

    _spend(world, 3.2)
    dollars = _limits(world, run_id, token)["review_dollars"]
    assert dollars["reached"] and dollars["most"] == 6.0
    assert dollars["holds"].startswith("This project's reviews may cost $3.00 a month")
    # The standing work is told, and it calls for a turn.
    with world.sessions() as db:
        project = db.scalars(select(ProjectRecord).where(ProjectRecord.name == PROJECT)).one()
        review_settings.forget(project.id)
        seen = standing.survey(db, project)
    assert [held["limit"] for held in seen["limits_held"]] == ["review_dollars"]
    assert "1 limit(s) of tokens or money hold its reviews back" in standing.calls_for(
        seen, datetime.now(UTC)
    )
    before = standing.signature(seen)

    # One raise at most doubles it, and it is never lowered.
    text, error = _raise(world, run_id, token, "review_dollars", 7)
    assert error and "at most $6.00" in text
    text, error = _raise(world, run_id, token, "review_dollars", 2)
    assert error and "never lowered" in text
    text, error = _raise(world, run_id, token, "review_dollars", 6)
    assert not error and text.startswith("Done: Raise a limit of Falcone workflow"), text
    assert "from $3.00 to $6.00" in text
    with world.sessions() as db:
        project = db.scalars(select(ProjectRecord).where(ProjectRecord.name == PROJECT)).one()
        row = db.scalars(select(ReviewSettings)).one()
        # Counted from the month's beginning still: the raise did not forgive what was spent.
        assert (row.dollar_limit, row.dollars_from) == (6.0, None)
        assert review_settings.over(db, project.id) is None
        after = standing.survey(db, project)
    assert after["limits_held"] == [] and standing.signature(after) != before
    (applied,) = [action for action in world.actions() if action.tool == "raise_limit"][-1:]
    assert applied.outcome == "applied" and applied.arguments["limit"] == "review_dollars"
    assert applied.reason == "The typing of new issues stands still at it."

    # What the administrator set to nothing is a decision, not a limit that ran out.
    with world.sessions.begin() as db:
        db.scalars(select(ReviewSettings)).one().dollar_limit = 0
        pid = db.scalars(select(ProjectRecord.id)).one()
    review_settings.forget(pid)
    text, error = _raise(world, run_id, token, "review_dollars", 5)
    assert error and "set it to nothing" in text


async def test_the_same_limit_is_raised_twice_a_day_and_then_the_administrator_is_asked(
    world: Any,  # noqa: F811
) -> None:
    world.account("claude one", "claude")
    run_id, token = await world.running_turn()
    assert _limits(world, run_id, token)["evidence_run_tokens"]["most"] == 24_000
    for to in (24_000, 48_000):
        text, error = _raise(world, run_id, token, "evidence_run_tokens", to)
        assert not error and text.startswith("Done:"), text
    found = _limits(world, run_id, token)["evidence_run_tokens"]
    assert (found["set_to"], found["raised_within_a_day"]) == (48_000, 2)
    # Tokens are whole, and the third raise within the day waits.
    text, error = _raise(world, run_id, token, "evidence_run_tokens", 60_000.5)
    assert error and "whole number" in text
    text, error = _raise(world, run_id, token, "evidence_run_tokens", 96_000)
    assert not error and text.startswith("Not done:") and "2 times within a day" in text
    with world.sessions() as db:
        pid = db.scalars(select(ProjectRecord.id)).one()
        assert review_settings.number(db, pid, "evidence_tokens") == 48_000
    (waiting,) = world.toolbox.pending()
    assert "from 48,000 tokens to 96,000 tokens" in waiting["summary"]
    # Another limit of the project is not held to that count.
    text, error = _raise(world, run_id, token, "review_run_tokens", 2_000_000)
    assert not error and text.startswith("Done:"), text
    # The administrator's word carries the third out.
    decided = world.toolbox.decide(UUID(waiting["action_id"]), accept=True, via="console")
    assert decided["outcome"] == "accepted"
    with world.sessions() as db:
        assert review_settings.number(db, pid, "evidence_tokens") == 96_000
    # Nothing goes beyond what the form takes.
    text, error = _raise(world, run_id, token, "review_run_tokens", 5_000_001)
    assert error and "at most 4,000,000 tokens" in text


async def test_the_tokens_of_a_project_are_raised_by_what_the_question_that_waits_needs(
    world: Any,  # noqa: F811
) -> None:
    world.account("claude one", "claude")
    run_id, token = await world.running_turn()
    # A project with no limit of tokens is held by none.
    text, error = _raise(world, run_id, token, "review_tokens", 5_000)
    assert error and "no such limit" in text
    with world.sessions.begin() as db:
        pid = db.scalars(select(ProjectRecord.id)).one()
        db.add(
            ProjectReviewBudget(
                project_id=pid, token_limit=1_000, used=900, reserved=0, required=2_000
            )
        )
    found = _limits(world, run_id, token)["review_tokens"]
    assert found["holds"] == "A question that holds 2,000 tokens waits, and 100 are left."
    # More than double, where the question that waits needs more: it and the same again.
    assert found["most"] == 4_900
    text, error = _raise(world, run_id, token, "review_tokens", 4_900)
    assert not error and text.startswith("Done:"), text
    with world.sessions() as db:
        row = db.get_one(ProjectReviewBudget, pid)
        assert (row.token_limit, row.required) == (4_900, None)
    assert _limits(world, run_id, token)["review_tokens"]["holds"] is None
