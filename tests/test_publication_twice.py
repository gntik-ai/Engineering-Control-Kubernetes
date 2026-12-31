"""An issue the platform created itself has one record here, also when GitHub's answer to
the creation was lost and the repository was read before the record had its number."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update

from engineering_control.dashboard.planning_queue import queue_review
from engineering_control.dashboard.workspace_issues import MARK, import_issues
from engineering_control.dashboard.workspace_publishing import NOT_THERE, SETTLED, TWICE
from engineering_control.db.models import (
    BacklogItem,
    PlanningReview,
    ProjectRecord,
    WorkspaceAction,
    WorkspaceImport,
)
from tests.test_dashboard_web import _authenticated_client
from tests.test_workspace_review import PublishingFixture

NUMBER = 2010


def lost(repo: Any, remote: PublishingFixture) -> tuple[UUID, UUID]:
    """An approved record whose issue was created on GitHub while the answer was lost:
    the record has no number, and its publication is uncertain."""
    with repo.sessions.begin() as db:
        project = db.scalar(select(ProjectRecord).where(ProjectRecord.name == "falcone"))
        db.add(
            WorkspaceImport(
                project_id=project.id,
                repository=project.source_repository,
                branch="main",
                stage="complete",
            )
        )
        item = BacklogItem(
            project_id=project.id,
            title="Export the audit trail",
            description="As asked in the review.",
            source="manual",
            state="proposed",
            workspace_review="publishing",
        )
        db.add(item)
        db.flush()
        action = WorkspaceAction(
            project_id=project.id,
            operation="create",
            local_id=item.id,
            repository=project.source_repository,
            status="uncertain",
        )
        db.add(action)
        db.flush()
        remote.issues[NUMBER] = {
            "number": NUMBER,
            "state": "open",
            "title": item.title,
            "body": "As asked in the review.\n\n" + MARK.format(action.id),
            "labels": [],
            "closed_at": None,
            "html_url": f"https://github.com/gntik-ai/falcone/issues/{NUMBER}",
        }
        return item.id, action.id


def read(repo: Any, remote: PublishingFixture) -> None:
    """The repository is read, as the inventory does it."""
    with repo.sessions.begin() as db:
        project = db.scalar(select(ProjectRecord).where(ProjectRecord.name == "falcone"))
        import_issues(db, project, [dict(remote.issues[NUMBER])])


def records(repo: Any) -> int:
    with repo.sessions() as db:
        return int(db.scalar(select(func.count()).select_from(BacklogItem)) or 0)


def test_reading_the_repository_leaves_an_issue_the_platform_is_creating(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    remote = PublishingFixture()
    try:
        item, action = lost(repo, remote)
        before = records(repo)
        read(repo, remote)
        # No second record of the same issue: before, one was made here, and the
        # publication then failed on it every five minutes for ever.
        assert records(repo) == before
        done = asyncio.run(repo.publishing.sync("falcone", action, remote))
        assert done == {"project": "falcone", "status": "done", "number": NUMBER}
        with repo.sessions() as db:
            row = db.get(BacklogItem, item)
            assert (row.issue_number, row.workspace_review) == (NUMBER, "approved")
        # Read again it is the record's own issue, known by its number.
        read(repo, remote)
        assert records(repo) == before
    finally:
        client.__exit__(None, None, None)


def twin(repo: Any, review: str) -> UUID:
    with repo.sessions.begin() as db:
        project = db.scalar(select(ProjectRecord).where(ProjectRecord.name == "falcone"))
        row = BacklogItem(
            project_id=project.id,
            title="Export the audit trail",
            source="github",
            state="proposed",
            repository=project.source_repository,
            issue_number=NUMBER,
            workspace_review=review,
        )
        db.add(row)
        db.flush()
        queue_review(db, project.id, "issues", row.id, row.title)
        return row.id


def test_a_second_record_nobody_worked_with_is_set_aside(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    remote = PublishingFixture()
    try:
        item, action = lost(repo, remote)
        other = twin(repo, "pending")
        done = asyncio.run(repo.publishing.sync("falcone", action, remote))
        assert done == {"project": "falcone", "status": "done", "number": NUMBER}
        with repo.sessions() as db:
            assert db.get(BacklogItem, item).issue_number == NUMBER
            aside = db.get(BacklogItem, other)
            assert (aside.issue_number, aside.workspace_review, aside.state) == (
                None,
                "deleted_draft",
                "skipped",
            )
            review = db.scalar(select(PlanningReview).where(PlanningReview.record_id == other))
            assert review.status == "dismissed"
        assert repo.publishing.due() == []
    finally:
        client.__exit__(None, None, None)


def test_a_second_record_that_was_worked_with_is_left_and_said_once(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    remote = PublishingFixture()
    try:
        item, action = lost(repo, remote)
        other = twin(repo, "approved")
        said = asyncio.run(repo.publishing.sync("falcone", action, remote))
        assert said == {
            "project": "falcone",
            "status": "needs_attention",
            "detail": TWICE.format(number=NUMBER),
        }
        with repo.sessions() as db:
            assert db.get(BacklogItem, item).issue_number is None
            assert db.get(BacklogItem, other).issue_number == NUMBER
            assert db.get(WorkspaceAction, action).status == "blocked"
        # Not asked again by itself, and it stands with what waits for the administrator.
        assert repo.publishing.due() == []
        waiting = client.get("/api/dashboard/projects/falcone/synchronization").json()["items"]
        assert [(w["status"], w["detail"]) for w in waiting] == [
            ("blocked", TWICE.format(number=NUMBER))
        ]
    finally:
        client.__exit__(None, None, None)


def quiet_for(repo: Any, action: UUID, time: timedelta) -> None:
    """Nobody has touched the publication for this long."""
    with repo.sessions.begin() as db:
        db.execute(
            update(WorkspaceAction)
            .where(WorkspaceAction.id == action)
            .values(updated_at=datetime.now(UTC) - time)
        )


def test_an_issue_github_never_created_is_created_after_a_second_look(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    remote = PublishingFixture()
    try:
        item, action = lost(repo, remote)
        del remote.issues[NUMBER]  # GitHub answered 500 and made nothing.
        said = {"project": "falcone", "status": "needs_attention", "detail": NOT_THERE}
        assert asyncio.run(repo.publishing.sync("falcone", action, remote)) == said
        # Asked again at once it is only looked for: GitHub's list may be behind.
        assert asyncio.run(repo.publishing.sync("falcone", action, remote)) == said
        assert remote.creates == 0
        assert ("falcone", action) not in repo.publishing.due()
        quiet_for(repo, action, SETTLED + timedelta(minutes=1))
        assert ("falcone", action) in repo.publishing.due()
        first = asyncio.run(repo.publishing.sync("falcone", action, remote))
        if first["status"] != "done":  # This GitHub loses the answer to its first creation.
            first = asyncio.run(repo.publishing.sync("falcone", action, remote))
        assert first["status"] == "done"
        assert remote.creates == 1
        with repo.sessions() as db:
            row = db.get(BacklogItem, item)
            assert (row.issue_number, row.workspace_review) == (first["number"], "approved")
    finally:
        client.__exit__(None, None, None)


def test_an_issue_that_turns_up_late_is_not_created_again(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    remote = PublishingFixture()
    try:
        item, action = lost(repo, remote)
        late = remote.issues.pop(NUMBER)
        assert asyncio.run(repo.publishing.sync("falcone", action, remote))["detail"] == NOT_THERE
        quiet_for(repo, action, SETTLED + timedelta(minutes=1))
        remote.issues[NUMBER] = late
        done = asyncio.run(repo.publishing.sync("falcone", action, remote))
        assert done == {"project": "falcone", "status": "done", "number": NUMBER}
        assert remote.creates == 0
        with repo.sessions() as db:
            assert db.get(BacklogItem, item).issue_number == NUMBER
    finally:
        client.__exit__(None, None, None)
