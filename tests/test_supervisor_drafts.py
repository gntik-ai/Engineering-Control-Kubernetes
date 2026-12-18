"""A supervisor draft the administrator accepts again with new words keeps those words."""

from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import select

from engineering_control.dashboard.project_records import active_project
from engineering_control.db.models import BacklogItem, PlanningReview, ProjectIssueStory
from engineering_control.supervisor.learning import draft_issue
from tests.test_dashboard_web import _authenticated_client
from tests.test_project_coverage import seed
from tests.test_workspace_progress import post

TITLE = "Alpha: one fixed worker pool can be installed"


def _draft(repo: Any, body: str) -> dict[str, Any]:
    with repo.sessions.begin() as db:
        return draft_issue(
            db,
            active_project(db, "falcone"),
            title=TITLE,
            body=body,
            origin="supervisor-issue:pool",
            category="enhancement",
            facts={},
        )


def test_an_accepted_revision_of_a_pending_draft_replaces_its_text(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    ids = seed(repo)
    first = _draft(repo, "## Observed\nThe profile is enabled.")
    assert not first["existing"] and not first["revised"]
    with repo.sessions.begin() as db:
        job = db.get(PlanningReview, (ids["project"], "issues", UUID(first["id"])))
        job.status = "running"
    again = _draft(repo, "## Observed\nThe profile is allowed for non-production only.")
    assert again["id"] == first["id"] and again["existing"] and again["revised"]
    with repo.sessions() as db:
        item = db.get(BacklogItem, UUID(again["id"]))
        assert item.description.endswith("allowed for non-production only.")
        # What was reviewed of the old words is not kept for the new ones.
        assert db.get(PlanningReview, (ids["project"], "issues", item.id)).status == "queued"
    # The same words again change nothing.
    assert not _draft(repo, "## Observed\nThe profile is allowed for non-production only.")[
        "revised"
    ]
    # Once published, a draft keeps the words it was published with.
    with repo.sessions.begin() as db:
        db.get(BacklogItem, UUID(again["id"])).issue_number = 12
    assert not _draft(repo, "## Observed\nOther words.")["revised"]
    client.close()


def test_an_issue_without_a_story_can_have_its_text_edited(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    ids = seed(repo)
    made = _draft(repo, "## Observed\nOld words.")
    edited = post(
        client,
        "planning/issues/" + made["id"] + "/update",
        title=TITLE,
        description="## Observed\nNew words.",
        story_ids=[],
    )
    assert edited.status_code == 200, edited.text
    with repo.sessions() as db:
        assert db.get(BacklogItem, UUID(made["id"])).description == "## Observed\nNew words."
    # One linked to a Story still keeps one.
    story = ids["Respond to failures"]
    with repo.sessions.begin() as db:
        db.add(
            ProjectIssueStory(project_id=ids["project"], item_id=UUID(made["id"]), story_id=story)
        )
    unlinked = post(
        client,
        "planning/issues/" + made["id"] + "/update",
        title=TITLE,
        description="## Observed\nNewer words.",
        story_ids=[],
    )
    assert unlinked.status_code == 422
    with repo.sessions() as db:
        assert db.scalars(
            select(ProjectIssueStory.story_id).where(ProjectIssueStory.item_id == UUID(made["id"]))
        ).all() == [story]
    client.close()
