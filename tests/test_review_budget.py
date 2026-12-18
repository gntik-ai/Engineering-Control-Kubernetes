"""Project review allowances govern provider dispatch across independent workers."""

import asyncio
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import select

from engineering_control.dashboard import review_budget, review_settings
from engineering_control.dashboard.workspace_import import WorkspaceImports
from engineering_control.db.models import (
    PlanningReview,
    ProjectConnection,
    ProjectReviewBudget,
    WorkspaceModelUsage,
)
from engineering_control.models.service import ModelError, Models, Question, Reply
from tests.lined import Lined
from tests.test_dashboard_web import _authenticated_client
from tests.test_project_connections import F, write
from tests.test_project_coverage import CoverageModel, run_available, seed
from tests.test_workspace_progress import BASE, post

QUESTION = Question(
    choices=(("fixture", "analysis"),),
    system="Review.",
    prompt="Job",
    schema={"type": "object"},
    max_tokens=50,
)


def test_concurrent_workflows_share_admission_and_metering(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    pid = repo.projects.identity_of("falcone")
    peer = repo.projects.identity_of("llmwiki")
    reserve = review_budget.reservation_size(QUESTION)
    pending, release = asyncio.Event(), asyncio.Event()
    calls = []

    class Provider:
        async def ask(self, question: Question, *, retry: bool) -> Reply:
            calls.append(retry)
            pending.set()
            await release.wait()
            return Reply(
                {}, "", "fixture", "analysis", uuid4(), "Test", {"input": 3, "output": 4}, 0, 1
            )

    # Its questions go through the line: a call holds its tokens from when it is sent.
    model = cast(Models, Lined(repo.sessions, Provider()))

    async def ask(project, workflow):
        return await review_budget.ask_review(
            repo.sessions, project, model, QUESTION, workflow, retry=True
        )

    async def exercise() -> None:
        first = asyncio.create_task(ask(pid, "project_coverage"))
        await asyncio.wait_for(pending.wait(), 3)
        # The project has room for one call. A second one does not fit beside the first
        # and would fit without it: it is not refused, it waits for the first to come
        # back, holding nothing, and is not sent meanwhile.
        second = asyncio.create_task(ask(pid, "connection_review"))
        await asyncio.sleep(0.4)
        assert not second.done() and calls == [False]
        with repo.sessions() as db:
            assert review_budget.status(db, pid) == {
                "limit": reserve,
                "used": 0,
                "reserved": reserve,
                "required": None,
            }
        release.set()
        await first
        # The first used some of the room: now the second would not fit even alone, and
        # is refused without having been sent.
        with pytest.raises(review_budget.ReviewBudgetHeld):
            await asyncio.wait_for(second, 10)
        assert calls == [False]
        with pytest.raises(review_budget.ReviewBudgetHeld):
            await ask(pid, "automatic_review_linking")
        await ask(peer, "connection_review")
        assert calls == [False, True]  # Unconfigured projects retain their former retry policy.

    try:
        assert post(client, "review-budget", expected_limit=None, token_limit=-1).status_code == 422
        forbidden = client.post(
            BASE + "review-budget",
            json={"token_limit": reserve, "expected_limit": None, "csrf_token": "x" * 40},
        )
        assert forbidden.status_code == 403
        assert (
            post(client, "review-budget", expected_limit=None, token_limit=reserve).status_code
            == 200
        )
        asyncio.run(exercise())
        data = client.get(BASE + "planning-reviews").json()["review_budget"]
        assert data == {"limit": reserve, "used": 7, "reserved": 0, "required": reserve}
        assert (
            post(client, "review-budget", expected_limit=None, token_limit=999).status_code == 409
        )
        assert (
            post(client, "review-budget", expected_limit=reserve, token_limit=reserve + 7).json()[
                "required"
            ]
            is None
        )
        with repo.sessions() as db:
            ledger = [
                (r.project_id, r.usage["workflow"]) for r in db.scalars(select(WorkspaceModelUsage))
            ]
            assert ledger == [(pid, "project_coverage"), (peer, "connection_review")]
    finally:
        client.__exit__(None, None, None)


def test_budget_holds_workers_until_authorized_and_preserves_manual_stops(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    ids = seed(repo)
    try:
        con = write(client, F, other="falcone-serverless", relation="depends_on").json()["id"]
        with repo.sessions.begin() as db:
            db.add(
                PlanningReview(
                    project_id=ids["project"],
                    kind="stories",
                    record_id=ids["Respond to failures"],
                    title="Respond",
                    scope="full",
                )
            )
        assert post(client, "review-budget", expected_limit=None, token_limit=2).status_code == 200
        assert post(client, "import/coverage", version=7, links_only=True).status_code == 200
        models = CoverageModel()
        imports = WorkspaceImports(repo.sessions)
        asyncio.run(run_available(imports, models))
        assert not models.comparisons
        held = imports.status("falcone")
        assert (
            held["budget_held"] and not held["busy"] and held["coverage_run"]["state"] == "running"
        )
        assert imports._due_coverage() is None
        assert repo.planning_analysis.claim() is None
        assert repo.connection_analysis.claim() is None
        assert client.get(F + "/" + con).json()["budget_held"]
        assert post(client, "planning-reviews/pause", paused=True).status_code == 200
        conn = client.get(F + "/" + con).json()
        assert (
            write(
                client, F + "/" + con + "/pause", control_id=conn["control_id"], paused=True
            ).status_code
            == 200
        )
        assert (
            post(client, "review-budget", expected_limit=2, token_limit=200_000).json()["required"]
            is None
        )
        assert repo.planning_analysis.claim() is None and repo.connection_analysis.claim() is None
        asyncio.run(run_available(WorkspaceImports(repo.sessions), models))
        assert (
            models.comparisons and imports.status("falcone")["coverage_run"]["state"] == "completed"
        )
        with repo.sessions() as db:
            assert review_budget.status(db, ids["project"])["used"] == len(models.comparisons) * 12
            assert db.scalar(select(ProjectConnection.status)) == "paused"
    finally:
        client.__exit__(None, None, None)


def test_a_project_at_its_limit_in_dollars_is_not_taken_up_for_planning_reviews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Taken up, each review was refused for the dollars and put back at once, and the
    next taken: the worker went round the project's queue without end."""
    client, repo = _authenticated_client(tmp_path)
    ids = seed(repo)
    monkeypatch.setattr(review_settings, "FRESH_SECONDS", 0.0)
    try:
        with repo.sessions.begin() as db:
            db.add(
                PlanningReview(
                    project_id=ids["project"],
                    kind="stories",
                    record_id=ids["Respond to failures"],
                    title="Respond",
                    scope="full",
                )
            )
        spent = {"dollar_limit": 0.005, "makers": ["fixture"], "rounds": 1}
        assert post(client, "review-settings", **spent).status_code == 200
        # The limit counts what was spent since it was set.
        with repo.sessions.begin() as db:
            db.add(
                WorkspaceModelUsage(
                    project_id=ids["project"],
                    usage={"cost": 0.01, "workflow": "automatic_review"},
                )
            )
        assert repo.planning_analysis.claim() is None
        raised = {**spent, "dollar_limit": 1}
        assert post(client, "review-settings", **raised).status_code == 200
        assert repo.planning_analysis.claim() is not None
    finally:
        client.__exit__(None, None, None)


def test_ambiguous_provider_failure_keeps_capacity_reserved(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    pid = repo.projects.identity_of("falcone")
    size = review_budget.reservation_size(QUESTION)

    class Broken:
        def __init__(self, reason: str):
            self.reason = reason

        async def ask(self, q: Question, *, retry: bool):
            raise ModelError(self.reason, "No confirmed usage")

    try:
        review_budget.authorize(repo.sessions, "falcone", None, size)
        for reason, expected in (("no_account", 0), ("no_answer", size)):
            with pytest.raises(ModelError):
                asyncio.run(
                    review_budget.ask_review(
                        repo.sessions,
                        pid,
                        cast(Models, Lined(repo.sessions, Broken(reason))),
                        QUESTION,
                        "automatic_review",
                    )
                )
            with repo.sessions() as db:
                assert review_budget.status(db, pid)["reserved"] == expected
        with pytest.raises(review_budget.ReviewBudgetHeld):
            review_budget.reserve(repo.sessions, pid, size)
    finally:
        client.__exit__(None, None, None)


def test_metered_invalid_reply_settles_the_reservation(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    pid = repo.projects.identity_of("falcone")

    class Invalid:
        async def ask(self, q: Question, *, retry: bool):
            raise ModelError(
                "no_answer",
                "Invalid output",
                metered=Reply({}, "", "fixture", "analysis", uuid4(), "Test", {"tokens": 13}, 0, 1),
            )

    try:
        limit = review_budget.reservation_size(QUESTION)
        review_budget.authorize(repo.sessions, "falcone", None, limit)
        with pytest.raises(ModelError):
            asyncio.run(
                review_budget.ask_review(
                    repo.sessions, pid, cast(Models, Invalid()), QUESTION, "connection_review"
                )
            )
        with repo.sessions() as db:
            assert review_budget.status(db, pid) == {
                "limit": limit,
                "required": None,
                "used": 13,
                "reserved": 0,
            }
            assert db.scalar(select(WorkspaceModelUsage.usage))["tokens"] == 13
    finally:
        client.__exit__(None, None, None)


def test_what_no_call_holds_is_shown_and_given_back_at_the_administrators_word(
    tmp_path: Path,
) -> None:
    client, repo = _authenticated_client(tmp_path)
    pid = repo.projects.identity_of("falcone")
    size = review_budget.reservation_size(QUESTION)

    class Silent:
        async def ask(self, q: Question, *, retry: bool):
            raise ModelError("no_answer", "No confirmed usage")

    class Waits:
        def __init__(self) -> None:
            self.sent, self.release = asyncio.Event(), asyncio.Event()

        async def ask(self, q: Question, *, retry: bool) -> Reply:
            self.sent.set()
            await self.release.wait()
            return Reply(
                {}, "", "fixture", "analysis", uuid4(), "Test", {"input": 3, "output": 4}, 0, 1
            )

    def held() -> dict[str, int]:
        return client.get(BASE + "planning-reviews").json()["review_held"]

    try:
        review_budget.authorize(repo.sessions, "falcone", None, 3 * size)
        # A request that went out and whose end nobody can tell keeps what it held.
        with pytest.raises(ModelError):
            asyncio.run(
                review_budget.ask_review(
                    repo.sessions,
                    pid,
                    cast(Models, Lined(repo.sessions, Silent())),
                    QUESTION,
                    "automatic_review",
                )
            )
        assert held() == {
            "reserved": size,
            "by_calls": 0,
            "by_evidence": 0,
            "by_records": 0,
            "by_nobody": size,
        }

        async def while_one_is_out() -> None:
            # What a call that is out holds is its own, and is not given back.
            waits = Waits()
            model = cast(Models, Lined(repo.sessions, waits))
            out = asyncio.create_task(
                review_budget.ask_review(repo.sessions, pid, model, QUESTION, "automatic_review")
            )
            await asyncio.wait_for(waits.sent.wait(), 5)
            assert held() | {"reserved": 0} == {
                "reserved": 0,
                "by_calls": size,
                "by_evidence": 0,
                "by_records": 0,
                "by_nobody": size,
            }
            # The number that was shown is said with the word: another one is refused.
            assert post(client, "review-budget/unheld", expected=size + 1).status_code == 409
            given = post(client, "review-budget/unheld", expected=size)
            assert given.status_code == 200, given.text
            assert given.json()["given_back"] == size and given.json()["reserved"] == size
            assert held()["by_nobody"] == 0 and held()["by_calls"] == size
            waits.release.set()
            await out

        asyncio.run(while_one_is_out())
        with repo.sessions() as db:
            assert review_budget.status(db, pid) == {
                "limit": 3 * size,
                "used": 7,
                "reserved": 0,
                "required": None,
            }
        # Nothing is left to give back, and the page offers nothing.
        again = post(client, "review-budget/unheld", expected=size)
        assert again.status_code == 409 and "Nothing is held" in again.text
        assert post(client, "review-budget/unheld", expected=0).status_code == 422

        # A project on hold for what was short goes on where the room is enough again.
        with repo.sessions.begin() as db:
            row = db.get_one(ProjectReviewBudget, pid)
            row.reserved, row.required = 3 * size, size
        assert post(client, "review-budget/unheld", expected=3 * size).json()["required"] is None
    finally:
        client.__exit__(None, None, None)
