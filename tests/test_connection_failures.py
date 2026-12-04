"""A review of connections that fails says why, is told once, and waits when no account
has room for its question."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from engineering_control.db.models import (
    ProjectConnection,
    ProviderAccount,
    ReviewFlowRun,
    SupervisorIncident,
    WorkspaceImport,
)
from engineering_control.models.service import ModelError, Question, Reply
from engineering_control.supervisor.operations import Operations
from tests.test_dashboard_web import _authenticated_client
from tests.test_project_connections import ROOT, F, add_project, check, due, write


class Refuses:
    """A model that gives no answer, for a reason that passes or one that does not."""

    def __init__(self, detail: str, *, later: bool) -> None:
        self.detail, self.later, self.asked = detail, later, 0

    async def ask(self, q: Question, *, retry: bool) -> Reply:
        self.asked += 1
        raise ModelError("openai", self.detail, later=self.later)


def carried_out(client: Any, repo: Any, made: dict[str, str] | None = None) -> str:
    """A connection whose plan is carried out: the next tick asks a model."""
    target = add_project(repo)
    anchor = repo.planning.save("falcone", "epics", "FaaS orchestration", "Workflow lifecycle", [])
    epic = repo.planning.save("falcone-serverless", "epics", "Execution", "Runtime lifecycle", [])
    story = repo.planning.save(
        "falcone-serverless", "stories", "Durable jobs", None, [UUID(epic["id"])]
    )
    if made is not None:
        made.update(anchor=anchor["id"], story=story["id"])
    with repo.sessions.begin() as db:
        db.add(
            WorkspaceImport(
                project_id=target,
                repository="gntik-ai/falcone-serverless",
                branch="main",
                stage="complete",
            )
        )
        db.add(
            ProviderAccount(
                name="fixture",
                provider="openai",
                state="ready",
                sealed_key="test-only",
                models=["test-model"],
            )
        )
    key = write(
        client, F, other="falcone-serverless", relation="related", purpose="Integration"
    ).json()["id"]
    path = F + "/" + key
    assert (
        write(client, path + "/analyze", provider="openai", model="test-model").status_code == 200
    )
    check(repo, Refuses("never asked", later=False))
    assert client.get(path).json()["status"] == "planned"
    assert write(client, path + "/carry-out").status_code == 200
    return str(key)


class OneWrong:
    """A model whose answer holds a link that can be used and one to a record it was
    never offered."""

    def __init__(self, story: str) -> None:
        self.story, self.asked = story, 0

    async def ask(self, q: Question, *, retry: bool) -> Reply:
        self.asked += 1
        ctx = json.loads(q.prompt)
        results = []
        for record in ctx["records"] if ctx["source"] == "falcone" else []:
            for target in (self.story, str(uuid4())):
                results.append(
                    {
                        "source": record["source"]["id"],
                        "target": target,
                        "kind": "stories",
                        "action": "link",
                        "title": "",
                        "description": "",
                        "parents": [],
                        "reason": "Both define the lifecycle of durable jobs.",
                    }
                )
        return Reply(
            {"suggestions": results}, "", "openai", "test-model", uuid4(), "fixture", {}, 0.1, 1
        )


def told(repo: Any, now: datetime) -> list[tuple[str, str]]:
    """What the platform tells of the reviews at this moment: (state, the review's record)."""
    with repo.sessions.begin() as db:
        for incident in Operations._reviews(db, now):  # noqa: SLF001 - the noticing itself
            db.add(incident)
        db.flush()
        return [
            (i.state, str(i.facts["review"]))
            for i in db.scalars(
                select(SupervisorIncident)
                .where(SupervisorIncident.kind == "review_attention")
                .order_by(SupervisorIncident.created_at, SupervisorIncident.id)
            )
        ]


def test_a_failed_review_of_connections_says_why_and_is_told_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        key = carried_out(client, repo)
        model = Refuses("The answer was cut off at 5000 tokens.", later=False)
        with caplog.at_level(logging.WARNING):
            assert asyncio.run(repo.connection_analysis.tick(model))
        assert model.asked == 1
        # The connection says it, the log says it, and so does the record of the review:
        # before, the record was closed first and kept no reason.
        assert "cut off at 5000 tokens" in caplog.text and key in caplog.text
        with repo.sessions() as db:
            row = db.get(ProjectConnection, UUID(key))
            assert row.status == "failed" and "cut off" in row.detail
            first = db.get(ReviewFlowRun, row.review_run_id)
            assert first.outcome == "failed" and first.finished_at is not None
            assert first.findings["status"] == "failed"
            assert "cut off at 5000 tokens" in first.findings["detail"]
            first_id = str(first.id)
        now = datetime.now(UTC)
        assert told(repo, now) == [("waiting", first_id)]

        # It is asked again by its own worker and fails again, under a new record: the
        # earlier record is history then, and one failure stands in the inbox, not two.
        due(repo, key)
        assert asyncio.run(repo.connection_analysis.tick(model))
        with repo.sessions() as db:
            second_id = str(db.get(ProjectConnection, UUID(key)).review_run_id)
        assert second_id != first_id
        assert told(repo, now + timedelta(minutes=2)) == [
            ("handled", first_id),
            ("waiting", second_id),
        ]
        assert client.get(ROOT + "falcone/connections/" + key).json()["status"] == "failed"
    finally:
        client.__exit__(None, None, None)


def test_no_room_for_the_question_is_a_wait_and_not_a_failure(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        key = carried_out(client, repo)
        model = Refuses("No account of openai is ready right now.", later=True)
        before = datetime.now(UTC)
        assert asyncio.run(repo.connection_analysis.tick(model))
        with repo.sessions() as db:
            row = db.get(ProjectConnection, UUID(key))
            assert row.status == "queued" and row.lease is None
            assert "No account of openai is ready" in row.detail
            assert row.due_at.replace(tzinfo=UTC) > before + timedelta(minutes=4)
            record = db.get(ReviewFlowRun, row.review_run_id)
            assert record.finished_at is None and record.outcome is None
        assert told(repo, datetime.now(UTC)) == []
        # When there is room again the same batch is asked, under the same record.
        due(repo, key)
        assert asyncio.run(repo.connection_analysis.tick(model))
        assert model.asked == 2
        with repo.sessions() as db:
            assert db.get(ProjectConnection, UUID(key)).review_run_id == record.id
    finally:
        client.__exit__(None, None, None)


def test_a_suggestion_that_cannot_be_used_is_left_out_and_the_batch_is_kept(
    tmp_path: Path,
) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        made: dict[str, str] = {}
        key = carried_out(client, repo, made)
        model = OneWrong(made["story"])
        check(repo, model)
        path = F + "/" + key
        data = client.get(path).json()
        # Before, the one link to a record that was not offered failed the whole batch:
        # nothing of the answer was kept, and the same question was asked again every
        # ten minutes.
        assert data["status"] == "ready" and data["processed"] == data["total"]
        assert [(f["action"], f["target"]["id"]) for f in data["findings"]] == [
            ("link", made["story"])
        ]
        said = [h["message"] for h in data["history"] if "could not be used" in h["message"]]
        assert said == [
            "1 of the 2 suggestions test-model made for a batch could not be used and were "
            "left out: The selected target was not offered (1). The others were kept."
        ]
        with repo.sessions() as db:
            assert db.scalar(select(ReviewFlowRun.outcome)) == "succeeded"
    finally:
        client.__exit__(None, None, None)
