"""The platform's steps of making a queue: what type each issue is, which may be worked
on, and one queue for each type of work."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from engineering_control.dashboard.project_records import ProjectInvalid
from engineering_control.db.models import BacklogItem, BugRecord, ProjectSection
from engineering_control.supervisor import definition, queue_making
from tests.test_queues import world  # noqa: F401 - ``world`` is a fixture


def made(world: Any, *indexes: int, name: str = "Next") -> dict[str, Any]:  # noqa: F811
    return queue_making.make(
        world.sessions,
        world.queues,
        "falcone-workflow",
        name=name,
        reason="What matters most first.",
        entries=[(world.items[index], f"Place {place}") for place, index in enumerate(indexes)],
    )


def test_one_request_makes_a_queue_of_each_type_and_says_what_it_left_out(
    world: Any,  # noqa: F811
) -> None:
    with world.sessions.begin() as session:
        cookie, export, search, total = (session.get_one(BacklogItem, key) for key in world.items)
        # A confirmed bug, a bug with no severity yet, an enhancement, and an issue
        # nobody has typed.
        cookie.issue_labels, cookie.issue_number, cookie.issue_state = ["bug"], 11, "open"
        total.issue_labels, total.issue_state = ["bug"], "open"
        search.issue_labels = ["enhancement"]
        session.add(
            BugRecord(
                project_id=world.project_id,
                item_id=cookie.id,
                severity="high",
                confirmed_at=datetime.now(UTC),
            )
        )
        bugs = session.scalars(
            select(ProjectSection).where(
                ProjectSection.project_id == world.project_id, ProjectSection.key == "bugs"
            )
        ).one()
        bugs.flow_key = "fix-bug"
        bugs_section = bugs.id

    result = made(world, 2, 0, 1, 3, name="This week")
    assert result["process"] == "make-queue"
    # One request, two queues: a queue never holds both types.
    assert [(q["name"], q["kind"], q["items"], q["state"]) for q in result["queues"]] == [
        ("This week: bug fixing", "bugs", 1, "draft"),
        ("This week: enhancement development", "enhancements", 1, "draft"),
    ]
    assert [(entry["title"], entry["why"]) for entry in result["left_out"]] == [
        ("Export to CSV", "untyped"),
        ("Wrong total", "bug_not_ready"),
    ]
    assert "Give the bug a severity first" in result["left_out"][1]["reason"]
    assert result["types"][str(world.items[0])] == {"type": "bug", "by": "label"}
    for queue in result["queues"]:
        read = world.queues.get(UUID(queue["queue"]))
        assert (read["kind"], read["holds"], read["proposed_by"]) == (
            queue["kind"],
            queue["kind"],
            "supervisor",
        )
        assert read["entries"][0]["reason"].startswith("Place")
    # The bug that was admitted stands in the section Bugs now: what runs for it is the
    # flow that fixes a bug.
    with world.sessions() as session:
        assert session.get_one(BacklogItem, world.items[0]).section_id == bugs_section

    # What is in a queue already is left out the next time, and with nothing left to
    # queue nothing is made.
    with pytest.raises(ProjectInvalid) as nothing:
        made(world, 2, 0)
    assert "None of these issues can be queued" in str(nothing.value)
    assert "is in the queue “This week: enhancement development” already" in str(nothing.value)
    assert len(world.queues.listing(project="falcone-workflow")["items"]) == 2


def test_what_may_not_be_worked_on_is_left_out_with_the_reason(world: Any) -> None:  # noqa: F811
    with world.sessions.begin() as session:
        cookie, export, search, total = (session.get_one(BacklogItem, key) for key in world.items)
        for item in (cookie, export, search, total):
            item.issue_labels = ["enhancement"]
        export.state = "done"
        search.workspace_review = "publishing"
        total.section_id = None
    result = made(world, 0, 1, 2, 3)
    assert [(q["kind"], q["items"], q["name"]) for q in result["queues"]] == [
        ("enhancements", 1, "Next")
    ]
    assert {entry["title"]: entry["why"] for entry in result["left_out"]} == {
        "Export to CSV": "closed",
        "Slow search": "unapproved",
        "Wrong total": "unrouted",
    }
    with pytest.raises(ProjectInvalid, match="only once"):
        made(world, 1, 1)
    with pytest.raises(ProjectInvalid, match="its own project"):
        queue_making.make(
            world.sessions,
            world.queues,
            "falcone-workflow",
            name="X",
            reason="y",
            entries=[(world.elsewhere, "z")],
        )


def test_a_stored_definition_follows_the_tool_that_replaced_another() -> None:
    former = definition.FORMER_BODIES["order-a-queue"][0]
    stored = [
        {"key": "order-a-queue", "name": "Order a queue", "description": "x", "body": former},
        {"key": "route-an-item", "name": "Route", "description": "x", "body": "My own way."},
    ]
    queue, route = definition.current_skills(stored)
    # A skill the administrator never changed names the tool there is; one they wrote
    # stays as they wrote it.
    assert "make_queue" in queue["body"] and "propose_queue" not in queue["body"]
    assert route["body"] == "My own way."
    changed = [{**stored[0], "body": former + " And ask me first."}]
    assert definition.current_skills(changed)[0]["body"].endswith("And ask me first.")
    # What was said of the old tool holds for the new one.
    said = definition.merged_tools({"propose_queue": {"enabled": False, "mode": "confirm"}})
    assert said["make_queue"] == {"enabled": False, "mode": "confirm"}
    assert "propose_queue" not in said and "propose_queue" not in definition.TOOLS
    assert definition.merged_tools({})["make_queue"] == {"enabled": True, "mode": "automatic"}
    assert all("propose_queue" not in skill["body"] for skill in definition.DEFAULT_SKILLS)
