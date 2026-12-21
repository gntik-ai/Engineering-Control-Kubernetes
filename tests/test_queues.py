"""Queues of work and budgets: made, ordered, started, moved forward by the launcher, and
proposed by the supervisor."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import issue_types
from engineering_control.dashboard.accounts import Accounts
from engineering_control.dashboard.backlog_items import BacklogItems
from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    ProjectNotFound,
    ProjectRecords,
)
from engineering_control.dashboard.project_sections import SectionRecords
from engineering_control.dashboard.workspace_publishing import confirm_classification
from engineering_control.db.base import Base
from engineering_control.db.models import (
    BacklogItem,
    ModelCall,
    ProjectRecord,
    ProjectSection,
    ProviderAccount,
    SandboxRun,
    SandboxStep,
    WorkQueue,
    WorkQueueEntry,
    WorkspaceSource,
)
from engineering_control.sandbox.queues import Budgets, Queues
from engineering_control.sandbox.runs import Runs
from engineering_control.supervisor.service import toolbox_from
from tests.test_dashboard_accounts import _console

REPOSITORY = "gntik-ai/falcone-workflow"
TITLES = ("Expired cookie", "Export to CSV", "Slow search", "Wrong total")


@pytest.fixture
def world(tmp_path: Path) -> Any:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'queues.db'}")
    Base.metadata.create_all(engine)
    sessions: sessionmaker[Session] = sessionmaker(engine, expire_on_commit=False)
    projects = ProjectRecords(sessions)
    for name in ("falcone-workflow", "falcone"):
        projects.create(
            name=name,
            display_name=name.title(),
            repository=f"gntik-ai/{name}",
            default_branch="main",
        )
    SectionRecords(sessions).sync_core()
    with sessions.begin() as session:
        project = session.query(ProjectRecord).filter_by(name="falcone-workflow").one()
        other = session.query(ProjectRecord).filter_by(name="falcone").one()
        issues = session.query(ProjectSection).filter_by(project_id=project.id, key="issues").one()
        issues.flow_key = "deliver-issue"
        made = []
        for number, title in enumerate(TITLES, start=11):
            item = BacklogItem(
                project_id=project.id,
                section_id=issues.id,
                title=title,
                source="github",
                state="accepted",
                routed_by="label",
                repository=REPOSITORY,
                issue_number=number,
                issue_labels=[],
            )
            session.add(item)
            made.append(item)
        elsewhere = BacklogItem(
            project_id=other.id,
            title="Of another project",
            source="manual",
            state="accepted",
            issue_labels=[],
        )
        session.add(elsewhere)
        session.flush()
        item_ids = [item.id for item in made]
        elsewhere_id = elsewhere.id
        project_id = project.id

    class World:
        def __init__(self) -> None:
            self.sessions = sessions
            self.items = item_ids
            self.elsewhere = elsewhere_id
            self.project_id = project_id
            self.runs = Runs(sessions)
            self.budgets = Budgets(sessions)
            self.queues = Queues(sessions, self.runs, self.budgets)
            self.backlog = BacklogItems(sessions)
            self.accounts = Accounts(sessions)
            self.toolbox = toolbox_from(sessions, None)

        def queue(self, *indexes: int, **options: Any) -> dict[str, Any]:
            return self.queues.create(
                "falcone-workflow",
                name=options.pop("name", "Next"),
                item_ids=[item_ids[index] for index in (indexes or range(len(item_ids)))],
                **options,
            )

        def end(self, item_index: int, state: str, detail: str | None = None) -> None:
            """The run of an item ends that way."""
            with sessions.begin() as session:
                run = session.scalars(
                    select(SandboxRun)
                    .where(SandboxRun.item_id == item_ids[item_index])
                    .order_by(SandboxRun.created_at.desc())
                ).first()
                assert run is not None, "the item has no run"
                run.state = state
                run.detail = detail

        def states(self, queue_id: str) -> list[tuple[str, str]]:
            queue = self.queues.get(UUID(queue_id))
            return [(entry["title"], entry["state"]) for entry in queue["entries"]]

        def turn(self) -> UUID:
            """A turn of the supervisor that is running, for calls to its tools."""
            with sessions.begin() as session:
                run = SandboxRun(
                    kind="supervisor_turn",
                    state="running",
                    title="Turn",
                    cancel_requested=False,
                    data={},
                )
                session.add(run)
                session.flush()
                session.add(
                    SandboxStep(
                        run_id=run.id, position=1, name="answer", state="running", attempt=1
                    )
                )
                return run.id

    yield World()
    engine.dispose()


def test_a_queue_is_a_draft_of_open_items_of_one_project_in_order(world: Any) -> None:
    queue = world.queue(2, 0, 3, name="  Next  up ", at_once=2)
    assert (queue["name"], queue["state"], queue["at_once"]) == ("Next up", "draft", 2)
    assert (queue["project"], queue["proposed_by"]) == ("falcone-workflow", None)
    assert [entry["title"] for entry in queue["entries"]] == [
        "Slow search",
        "Expired cookie",
        "Wrong total",
    ]
    assert queue["counts"] == {
        "waiting": 3,
        "running": 0,
        "done": 0,
        "failed": 0,
        "skipped": 0,
        "total": 3,
    }
    assert queue["entries"][0]["section"] == {
        "key": "issues",
        "name": "Issues",
        "flow": "deliver-issue",
    }
    listed = world.queues.listing(project="falcone-workflow")["items"]
    assert [item["name"] for item in listed] == ["Next up"]
    assert world.queues.listing(project="falcone")["items"] == []
    # An item is in one queue under way at a time, and only an open item of the project.
    with pytest.raises(ProjectConflict, match="already in the queue Next up"):
        world.queue(0, name="Another")
    with pytest.raises(ProjectInvalid, match="its own project"):
        world.queues.create("falcone-workflow", name="Mixed", item_ids=[world.elsewhere])
    with pytest.raises(ProjectInvalid, match="only once"):
        world.queues.create("falcone-workflow", name="Twice", item_ids=[world.items[1]] * 2)
    world.backlog.set_state(world.items[1], "done")
    with pytest.raises(ProjectInvalid, match="not open any more"):
        world.queue(1, name="Closed")
    for wrong in ({"name": " "}, {"at_once": 0}, {"at_once": 5}):
        with pytest.raises(ProjectInvalid):
            world.queue(1, **{"name": "Other", **wrong})
    with pytest.raises(ProjectInvalid, match="at least one item"):
        world.queues.create("falcone-workflow", name="Empty", item_ids=[])
    with pytest.raises(ProjectNotFound):
        world.queues.create("nothing", name="Next", item_ids=[world.items[1]])
    assert world.queues.for_items([str(world.items[0]), str(world.items[1])]) == {
        str(world.items[0]): {"id": queue["id"], "name": "Next up", "state": "draft"}
    }


def test_a_queue_is_for_one_type_of_work_and_says_what_it_holds(world: Any) -> None:
    project = world.project_id

    def said() -> list[tuple[str | None, str | None]]:
        with world.sessions() as session:
            rows = session.scalars(
                select(BacklogItem).where(BacklogItem.project_id == project)
            ).all()
            found = issue_types.said(session, project, rows)
            # The rule that finds the bugs of a project says the same of each.
            bugs = set(session.scalars(issue_types.bugs_with_optional_stories(session, project)))
            assert bugs == {key for key, (kind, _by) in found.items() if kind == "bug"}
            return [found[key] for key in world.items]

    with world.sessions.begin() as session:
        one, two, three, four = (session.get_one(BacklogItem, key) for key in world.items)
        # A label, a title, the administrator's word, and what a model proposed and
        # nobody confirmed, which says nothing.
        one.issue_labels = [{"name": "Type: Bug"}]
        two.title = "[Bug] " + two.title
        three.execution_type, three.type_confirmed = "enhancement", True
        four.execution_type = "bug"
    assert said() == [
        ("bug", "label"),
        ("bug", "title"),
        ("enhancement", "administrator"),
        (None, None),
    ]

    # A queue for bugs takes bugs, and nothing else and nothing of no type.
    bugs_queue = world.queue(0, 1, name="Bugs", kind="bugs")
    assert (bugs_queue["kind"], bugs_queue["holds"]) == ("bugs", "bugs")
    assert bugs_queue["types"] == {"bugs": 2, "enhancements": 0, "untyped": 0}
    with pytest.raises(ProjectInvalid, match="is an enhancement: this queue is for bug fixing"):
        world.queues.add_items(UUID(bugs_queue["id"]), [world.items[2]])
    with pytest.raises(ProjectInvalid, match="has no type yet"):
        world.queues.add_items(UUID(bugs_queue["id"]), [world.items[3]])
    with pytest.raises(ProjectInvalid, match="is a bug: this queue is for enhancement"):
        world.queues.create(
            "falcone-workflow", name="Work", item_ids=[world.items[0]], kind="enhancements"
        )
    with pytest.raises(ProjectInvalid, match="for bug fixing or for enhancement development"):
        world.queue(3, name="Other", kind="audits")
    world.queues.discard(UUID(bugs_queue["id"]))
    # A queue made for no type holds what it is given, and says what that is.
    mixed = world.queue(0, 2, name="Both")
    assert (mixed["kind"], mixed["holds"]) == (None, "mixed")
    assert mixed["types"] == {"bugs": 1, "enhancements": 1, "untyped": 0}
    world.queues.discard(UUID(mixed["id"]))
    unsaid = world.queue(3, name="Unsaid")
    assert unsaid["holds"] == "untyped"
    world.queues.discard(UUID(unsaid["id"]))

    # What GitHub calls the issue says its type where nobody else has.
    with world.sessions.begin() as session:
        session.add(
            WorkspaceSource(
                project_id=project,
                key="issue:14",
                kind="issue",
                evidence={"issue_type": "Feature"},
            )
        )
    assert said()[3] == ("enhancement", "github type")
    work = world.queue(2, 3, name="Work", kind="enhancements")
    assert (work["kind"], work["holds"]) == ("enhancements", "enhancements")
    world.queues.discard(UUID(work["id"]))

    # Who said a type is kept with it.
    with world.sessions.begin() as session:
        item = session.get_one(BacklogItem, world.items[3])
        record = session.get_one(ProjectRecord, project)
        confirm_classification(session, record, item, "bug", by="models")
        assert (item.type_by, item.type_at is not None) == ("models", True)
        assert issue_types.said(session, project, [item])[item.id] == ("bug", "models")


def test_the_waiting_items_are_reordered_extended_and_taken_out(world: Any) -> None:
    queue = world.queue(0, 1, 2)
    queue_id = UUID(queue["id"])
    reordered = world.queues.reorder(queue_id, [world.items[2], world.items[0], world.items[1]])
    assert [entry["title"] for entry in reordered["entries"]] == [
        "Slow search",
        "Expired cookie",
        "Export to CSV",
    ]
    assert [entry["position"] for entry in reordered["entries"]] == [1, 2, 3]
    for wrong in ([world.items[0]], [world.items[0], world.items[1], world.items[3]]):
        with pytest.raises(ProjectConflict, match="every item that still waits"):
            world.queues.reorder(queue_id, wrong)
    extended = world.queues.add_items(queue_id, [world.items[3], world.items[0]])
    assert [entry["title"] for entry in extended["entries"]][-1] == "Wrong total"
    assert extended["counts"]["total"] == 4
    shortened = world.queues.remove_item(queue_id, world.items[0])
    assert "Expired cookie" not in [entry["title"] for entry in shortened["entries"]]
    with pytest.raises(ProjectNotFound):
        world.queues.remove_item(queue_id, world.items[0])
    changed = world.queues.update(queue_id, name="Soon", at_once=3)
    assert (changed["name"], changed["at_once"]) == ("Soon", 3)
    # A draft is discarded; its items stay in the backlog and are free for another queue.
    assert world.queues.discard(queue_id)["name"] == "Soon"
    with pytest.raises(ProjectNotFound):
        world.queues.get(queue_id)
    assert world.backlog.get(world.items[2])["state"] == "accepted"
    world.queue(2, name="Again")


def test_a_started_queue_runs_its_items_in_order(world: Any) -> None:
    queue = world.queue(0, 1, 2)
    queue_id = UUID(queue["id"])
    assert world.queues.advance() == 0, "a draft starts nothing"
    assert world.queues.start(queue_id)["state"] == "running"
    with pytest.raises(ProjectConflict, match="already running"):
        world.queues.start(queue_id)
    assert world.queues.advance() == 1
    assert world.states(queue["id"]) == [
        ("Expired cookie", "running"),
        ("Export to CSV", "waiting"),
        ("Slow search", "waiting"),
    ]
    (run,) = world.runs.listing()["items"]
    assert run["kind"] == "deliver_issue" and run["title"] == "#11 Expired cookie"
    assert world.queues.advance() == 0, "one at a time"
    # The next Issue needs this workflow to finish its approval step.
    world.end(0, "waiting")
    assert world.queues.advance() == 0
    first = world.queues.get(queue_id)["entries"][0]
    assert (first["state"], first["detail"]) == ("running", "Awaiting approval")
    world.end(0, "succeeded")
    assert world.queues.advance() == 1
    # What still waits can be reordered while the queue runs; what ran keeps its place.
    world.queues.pause(queue_id)
    assert world.queues.advance() == 0
    world.end(1, "succeeded")
    world.queues.advance()
    assert world.states(queue["id"])[1] == ("Export to CSV", "done")
    assert world.queues.get(queue_id)["state"] == "paused"
    with pytest.raises(ProjectConflict, match="Only an item that still waits"):
        world.queues.remove_item(queue_id, world.items[0])
    world.queues.start(queue_id)
    assert world.queues.advance() == 1
    world.end(2, "succeeded")
    world.queues.advance()
    finished = world.queues.get(queue_id)
    assert finished["state"] == "finished" and finished["finished_at"] is not None
    assert finished["counts"]["done"] == 3
    with pytest.raises(ProjectConflict, match="has finished"):
        world.queues.start(queue_id)
    # Given more to do, it is under way again and waits to be resumed.
    again = world.queues.add_items(queue_id, [world.items[3]])
    assert again["state"] == "paused" and "after it had finished" in again["pause_reason"]


def test_several_at_once_failures_in_a_row_and_items_that_cannot_start(world: Any) -> None:
    with world.sessions.begin() as session:
        # The second item's section has no flow: nothing can run for it.
        item = session.get(BacklogItem, world.items[1])
        audit = (
            session.query(ProjectSection)
            .filter_by(project_id=world.project_id, key="code-audit")
            .one()
        )
        item.section_id = audit.id
    queue = world.queue(0, 1, 2, 3, at_once=2)
    queue_id = UUID(queue["id"])
    world.queues.start(queue_id)
    assert world.queues.advance() == 1
    states = dict(world.states(queue["id"]))
    assert states["Expired cookie"] == "running" and states["Export to CSV"] == "skipped"
    skipped = world.queues.get(queue_id)["entries"][1]
    assert "no flow that can run here" in skipped["detail"]
    assert world.queues.advance() == 1, "the place of the skipped item is taken by the next"
    assert dict(world.states(queue["id"]))["Slow search"] == "running"
    world.end(0, "failed", "The tests failed.")
    world.queues.advance()
    assert world.queues.get(queue_id)["state"] == "running", "one failure does not stop it"
    world.end(2, "failed", "The reviewer asked for changes three times.")
    world.queues.advance()
    paused = world.queues.get(queue_id)
    assert paused["state"] == "paused" and "2 items in a row failed" in paused["pause_reason"]
    assert paused["entries"][2]["detail"] == "The reviewer asked for changes three times."
    assert [entry["kind"] for entry in world.queues.inbox()] == ["queue_paused"]
    # While an item still runs the queue cannot be discarded; once idle it can.
    assert dict(world.states(queue["id"]))["Wrong total"] == "running"
    with pytest.raises(ProjectConflict, match="is running"):
        world.queues.discard(queue_id)
    world.end(3, "cancelled")
    world.queues.advance()
    assert dict(world.states(queue["id"]))["Wrong total"] == "failed"
    world.queues.discard(queue_id)


def test_a_queue_whose_last_items_failed_finishes(world: Any) -> None:
    """A queue that paused itself with nothing left waiting could not be resumed ("No
    item of the queue waits to be worked on") and never finished: two such stood on
    14 December, and while they stood no further queue of enhancements was called for."""
    queue = world.queue(0, 2)
    queue_id = UUID(queue["id"])
    world.queues.start(queue_id)
    assert world.queues.advance() == 1
    world.end(0, "failed", "The tests failed.")
    assert world.queues.advance() == 1
    world.end(2, "failed", "Out of rounds.")
    world.queues.advance()
    ended = world.queues.get(queue_id)
    assert ended["state"] == "finished" and ended["pause_reason"] is None
    assert world.queues.inbox() == []

    # One that stands paused with nothing to go on with, as those two did, finishes too.
    other = world.queue(3)
    other_id = UUID(other["id"])
    world.queues.start(other_id)
    assert world.queues.advance() == 1
    world.end(3, "failed", "The agent declined.")
    with world.sessions.begin() as session:
        stood = session.get(WorkQueue, other_id)
        stood.state, stood.pause_reason = "paused", "2 items in a row failed."
        entry = session.query(WorkQueueEntry).filter_by(queue_id=other_id).one()
        entry.state = "failed"
    world.queues.advance()
    assert world.queues.get(other_id)["state"] == "finished"


def test_failures_looked_at_before_a_resume_do_not_pause_the_queue_again(world: Any) -> None:
    queue = world.queue(0, 2, 3)
    queue_id = UUID(queue["id"])
    world.queues.start(queue_id)
    assert world.queues.advance() == 1
    world.end(0, "failed", "The agent declined.")
    assert world.queues.advance() == 1
    world.end(2, "failed", "Out of rounds.")
    world.queues.advance()
    assert world.queues.get(queue_id)["state"] == "paused"
    # The administrator looked at the two and resumed: the next item starts.
    world.queues.start(queue_id)
    assert world.queues.advance() == 1
    assert dict(world.states(queue["id"]))["Wrong total"] == "running"
    # The second item is taken up again and fails once more while the third runs. Counted
    # with the failure before the resume, that stopped the queue a second time, and the
    # items behind were never tried.
    with world.sessions.begin() as session:
        entry = (
            session.query(WorkQueueEntry).filter_by(queue_id=queue_id, item_id=world.items[2]).one()
        )
        entry.state = "running"
        session.get(SandboxRun, entry.run_id).state = "running"
    world.queues.advance()
    world.end(2, "failed", "Out of rounds again.")
    world.queues.advance()
    going = world.queues.get(queue_id)
    assert going["state"] == "running" and going["pause_reason"] is None
    # Two that fail after the resume stop it, as before; these were its last, so there
    # is nothing to hold back and it finishes.
    world.end(3, "failed", "The tests failed.")
    world.queues.advance()
    ended = world.queues.get(queue_id)
    assert ended["state"] == "finished" and ended["pause_reason"] is None


def test_an_item_carried_through_by_a_later_run_of_its_own_is_done_in_its_queue(
    world: Any,
) -> None:
    """21 December: an item failed in its queue, was taken up again from the inbox by a run
    of its own and merged, and still stood as failed in the queue."""
    queue = world.queue(0, 2)
    queue_id = UUID(queue["id"])
    world.queues.start(queue_id)
    assert world.queues.advance() == 1
    world.end(0, "failed", "Blocked.")
    world.queues.pause(queue_id)
    world.queues.advance()
    assert dict(world.states(queue["id"]))["Expired cookie"] == "failed"
    # A run of an item of the queue's that failed, then another of the same item that
    # ends well afterwards.
    with world.sessions.begin() as session:
        failed = session.scalars(
            select(SandboxRun).where(SandboxRun.item_id == world.items[0])
        ).one()
        failed.finished_at = datetime.now(UTC) - timedelta(minutes=5)
        session.add(
            SandboxRun(
                kind="deliver_issue",
                state="succeeded",
                title="#11 Expired cookie",
                cancel_requested=False,
                data={},
                item_id=world.items[0],
                finished_at=datetime.now(UTC),
            )
        )
    world.queues.advance()
    states = dict(world.states(queue["id"]))
    assert states["Expired cookie"] == "done" and states["Slow search"] == "waiting"
    entry = next(e for e in world.queues.get(queue_id)["entries"] if e["title"] == "Expired cookie")
    assert entry["detail"] == "Carried through by a later run of its own."
    # A run that ended well before the failure says nothing of it.
    queue = world.queue(3)
    other_id = UUID(queue["id"])
    world.queues.start(other_id)
    assert world.queues.advance() == 1
    with world.sessions.begin() as session:
        session.add(
            SandboxRun(
                kind="deliver_issue",
                state="succeeded",
                title="#14 Wrong total",
                cancel_requested=False,
                data={},
                item_id=world.items[3],
                finished_at=datetime.now(UTC) - timedelta(days=1),
            )
        )
    with world.sessions.begin() as session:
        entry_row = session.query(WorkQueueEntry).filter_by(queue_id=other_id).one()
        own = session.get(SandboxRun, entry_row.run_id)
        own.state, own.finished_at = "failed", datetime.now(UTC)
    world.queues.advance()
    assert dict(world.states(queue["id"]))["Wrong total"] == "failed"


def test_budgets_hold_back_what_the_platform_starts_by_itself(world: Any) -> None:
    listing = world.budgets.listing()
    assert listing["platform"] == {
        "scope": "platform",
        "scope_id": None,
        "at_once": None,
        "per_day": None,
        "running": 0,
        "started_today": 0,
    }
    assert {row["name"] for row in listing["projects"]} >= {"falcone-workflow", "falcone"}
    saved = world.budgets.save("project", world.project_id, at_once=1, per_day=3)
    assert (saved["at_once"], saved["per_day"], saved["budget"]) == (1, 3, "Falcone-Workflow")
    queue = world.queue(0, 1, 2, 3, at_once=3)
    queue_id = UUID(queue["id"])
    world.queues.start(queue_id)
    assert world.queues.advance() == 1, "the queue allows three, the project's budget one"
    waiting = world.queues.get(queue_id)
    assert waiting["waiting_for"] == "The budget of this project allows 1 at the same time."
    world.end(0, "succeeded")
    assert world.queues.advance() == 1
    world.end(1, "succeeded")
    assert world.queues.advance() == 1
    world.end(2, "succeeded")
    assert world.queues.advance() == 0
    assert world.queues.get(queue_id)["waiting_for"] == (
        "The budget of this project allows 3 in a day; that is used up."
    )
    row = next(r for r in world.budgets.listing()["projects"] if r["name"] == "falcone-workflow")
    assert (row["running"], row["started_today"]) == (0, 3)
    # The platform's budget comes first; clearing a limit lifts it.
    world.budgets.save("project", world.project_id, at_once=None, per_day=None)
    world.budgets.save("platform", None, at_once=None, per_day=3)
    assert world.budgets.may_start("falcone-workflow") == (
        "The budget of the platform allows 3 in a day; that is used up."
    )
    world.budgets.save("platform", None, at_once=None, per_day=None)
    assert world.budgets.may_start("falcone-workflow") is None
    assert world.queues.advance() == 1
    for wrong in (
        ("team", None, {"at_once": 1, "per_day": None}),
        ("platform", None, {"at_once": 0, "per_day": None}),
        ("platform", None, {"at_once": None, "per_day": "many"}),
    ):
        with pytest.raises(ProjectInvalid):
            world.budgets.save(wrong[0], wrong[1], **wrong[2])
    with pytest.raises(ProjectNotFound):
        world.budgets.save("project", uuid4(), at_once=1, per_day=None)


def test_an_account_past_its_budget_of_steps_is_given_to_no_step(world: Any) -> None:
    first = UUID(world.accounts.create(name="claude one", provider="claude")["id"])
    second = UUID(world.accounts.create(name="claude two", provider="claude")["id"])
    for account in (first, second):
        world.accounts.signed_in(account, None)
    with pytest.raises(ProjectInvalid, match="set on the account itself"):
        world.budgets.save("account", first, at_once=2, per_day=None)
    world.budgets.save("account", first, at_once=None, per_day=1)

    def lease() -> UUID | None:
        run = world.runs.start_account_check(second)
        with world.sessions.begin() as session:
            step = session.scalars(
                select(SandboxStep).where(SandboxStep.run_id == UUID(run["id"]))
            ).one()
            step.account_id = None
            step.provider = "claude"
        found = world.runs.lease(step.id)
        if found is not None:
            world.runs.step_started(step.id, "pod")
        world.runs.run_finished(UUID(run["id"]), state="succeeded", outcome="ready", detail=None)
        return found.account_id if found else None

    used = {lease(), lease(), lease()}
    assert used == {first, second}
    row = next(r for r in world.budgets.listing()["accounts"] if r["name"] == "claude one")
    assert (row["per_day"], row["started_today"]) == (1, 1)
    # From now on only the other account is given out.
    assert {lease(), lease()} == {second}


async def test_a_draft_the_administrator_said_they_start_waits_for_them_whatever_the_project_lets(
    world: Any,
) -> None:
    # 16 December: drafts made on the administrator's word "starting is mine" were started
    # by the supervisor's own turn, in a project that lets it start work by itself.
    run_id = world.turn()
    definition = world.toolbox.conversation.definitions.current()

    async def call(tool: str, /, **arguments: Any) -> str:
        return (await world.toolbox.call(run_id, definition, tool, arguments)).text

    with world.sessions.begin() as session:
        for index in (0, 2):
            session.get_one(BacklogItem, world.items[index]).issue_labels = ["enhancement"]
        project = session.scalar(
            select(ProjectRecord).where(ProjectRecord.name == "falcone-workflow")
        )
        project.unasked = {**(project.unasked or {}), "start_unasked": True}

    async def made(name: str, index: int, **more: Any) -> str:
        said = await call(
            "make_queue",
            project="falcone-workflow",
            name=name,
            reason="In order.",
            items=[{"item": str(world.items[index]), "reason": "First."}],
            **more,
        )
        return str(json.loads(said[said.index("{") :])["queues"][0]["queue"])

    held = await made("Unblock delivery", 0, administrator_starts=True)
    assert world.queues.get(UUID(held))["administrator_starts"] is True
    said = await call("start_queue", queue=held, reason="It stands.")
    assert said.startswith("Not done:") and world.queues.get(UUID(held))["state"] == "draft"
    (pending,) = world.toolbox.pending()
    assert pending["reason"] == "It stands." or "Unblock delivery" in pending["summary"]
    # A draft made without that word is started at once where the project lets it.
    free = await made("Next", 2)
    assert (await call("start_queue", queue=free, reason="It stands.")).startswith("Done:")
    assert world.queues.get(UUID(free))["state"] == "running"


async def test_the_supervisor_proposes_a_queue_and_the_administrator_starts_it(world: Any) -> None:
    run_id = world.turn()
    definition = world.toolbox.conversation.definitions.current()

    async def call(tool: str, /, **arguments: Any) -> str:
        return (await world.toolbox.call(run_id, definition, tool, arguments)).text

    # Two enhancements, by their label; an issue nobody has typed; and a bug by its
    # label that has no severity yet.
    with world.sessions.begin() as session:
        for index, labels in ((0, ["enhancement"]), (2, ["enhancement"]), (3, ["bug"])):
            session.get_one(BacklogItem, world.items[index]).issue_labels = labels
    items = [
        {"item": str(world.items[2]), "reason": "The others build on it."},
        {"item": str(world.items[0]), "reason": "Small and safe."},
        {"item": str(world.items[1]), "reason": "Asked for."},
        {"item": str(world.items[3]), "reason": "It loses money."},
    ]
    said = await call(
        "make_queue",
        project="falcone-workflow",
        name="Search first",
        reason="Dependencies first, then the small ones.",
        items=items,
    )
    assert said.startswith(
        "Done: Make the queues “Search first” for falcone-workflow from 4 issues, one for "
        "each type of work among them"
    )
    made = json.loads(said[said.index("{") :])
    # One queue, of the type its issues are, made by the steps of the process.
    assert made["process"] == "make-queue"
    assert [(q["kind"], q["says"], q["items"]) for q in made["queues"]] == [
        ("enhancements", "Enhancement development", 2)
    ]
    # What was left out is said with the reason, and what said each issue's type.
    assert [(entry["title"], entry["why"]) for entry in made["left_out"]] == [
        ("Export to CSV", "untyped"),
        ("Wrong total", "bug_not_ready"),
    ]
    assert made["types"][str(world.items[2])] == {"type": "enhancement", "by": "label"}
    assert made["types"][str(world.items[1])] == {"type": None, "by": None}
    record = world.toolbox.record(decisions_only=False)["items"][0]
    assert record["tool"] == "make_queue" and record["detail"].startswith("Left out 2: “Export")
    (queue,) = json.loads(await call("list_queues", project="falcone-workflow"))
    assert (queue["state"], queue["proposed_by"]) == ("draft", "supervisor")
    assert (queue["kind"], queue["holds"]) == ("enhancements", "enhancements")
    read = json.loads(await call("get_queue", queue=queue["id"]))
    assert read["reason"] == "Dependencies first, then the small ones."
    assert [(entry["title"], entry["reason"]) for entry in read["items"]] == [
        ("Slow search", "The others build on it."),
        ("Expired cookie", "Small and safe."),
    ]
    # A proposed queue waits in the inbox until the administrator starts or discards it.
    (waiting,) = [e for e in world.toolbox.inbox_entries() if e["kind"].startswith("queue")]
    assert (waiting["kind"], waiting["queue"], waiting["count"]) == (
        "queue_proposed",
        "Search first",
        2,
    )
    # Its own draft the supervisor may reorder; starting it waits for the administrator.
    order = [str(world.items[0]), str(world.items[2])]
    assert (
        await call("reorder_queue", queue=queue["id"], items=order, reason="Safer.")
    ).startswith("Done:")
    assert (await call("reorder_queue", queue=queue["id"], items=order[:1], reason="x")).startswith(
        "Refused:"
    )
    said = await call("start_queue", queue=queue["id"], reason="You asked me to.")
    assert said.startswith("Not done:") and world.queues.get(UUID(queue["id"]))["state"] == "draft"
    (pending,) = world.toolbox.pending()
    assert pending["summary"] == "Start the queue “Search first” (falcone-workflow)."
    world.toolbox.decide(UUID(pending["action_id"]), accept=True, via="console")
    assert world.queues.get(UUID(queue["id"]))["state"] == "running"
    # A running queue is reordered only with the administrator's confirmation, and may be
    # paused by the supervisor itself, with its reason.
    said = await call("reorder_queue", queue=queue["id"], items=order, reason="Again.")
    assert said.startswith("Not done:") and "under way" in said
    assert (
        await call("pause_queue", queue=queue["id"], reason="Two runs failed on the same test.")
    ).startswith("Done:")
    paused = world.queues.get(UUID(queue["id"]))
    assert paused["state"] == "paused"
    assert paused["pause_reason"] == "Paused by the supervisor: Two runs failed on the same test."
    assert (await call("pause_queue", queue=queue["id"], reason="Again.")).startswith("Refused:")
    # None of the issues may be worked on: nothing is made, and it says why.
    nothing = await call(
        "make_queue",
        project="falcone-workflow",
        name="X",
        reason="y",
        items=[{"item": str(world.items[1]), "reason": "z"}],
    )
    assert nothing.startswith("Refused: None of these issues can be queued. “Export to CSV”")
    for tool, arguments in (
        ("get_queue", {"queue": str(uuid4())}),
        (
            "make_queue",
            {
                "project": "falcone-workflow",
                "name": "X",
                "reason": "y",
                "items": [{"item": str(world.elsewhere), "reason": "z"}],
            },
        ),
        (
            "make_queue",
            {
                "project": "falcone-workflow",
                "name": "X",
                "reason": "y",
                "items": [{"item": str(world.items[1])}],
            },
        ),
        (
            "make_queue",
            {
                "project": "nothing",
                "name": "X",
                "reason": "y",
                "items": [{"item": str(world.items[1]), "reason": "z"}],
            },
        ),
    ):
        assert (await call(tool, **arguments)).startswith("Refused:"), tool
    # Work the supervisor starts is held back by the budgets like a queue's next item.
    world.budgets.save("platform", None, at_once=None, per_day=1)
    world.runs.start_delivery(world.items[3], toolchain={})
    said = await call("start_item", item=str(world.items[1]), reason="You asked.")
    assert said == (
        "Refused: Nothing more can start right now. The budget of the platform allows 1 in "
        "a day; that is used up."
    )


def _post(client: TestClient, path: str, **fields: Any) -> httpx.Response:
    csrf = client.get("/api/dashboard/session").json()["csrf_token"]
    return client.post(f"/api/dashboard{path}", json={"csrf_token": csrf, **fields})


def test_queues_and_budgets_in_the_console(tmp_path: Path) -> None:
    client = _console(tmp_path, None)
    repository = client.app.state.dashboard_repository  # type: ignore[attr-defined]
    repository.sections.sync_core()
    with repository.sessions.begin() as session:
        project = session.query(ProjectRecord).filter_by(name="falcone").one()
        issues = session.query(ProjectSection).filter_by(project_id=project.id, key="issues").one()
        issues.flow_key = "deliver-issue"
        items = []
        for number, title in enumerate(TITLES[:3], start=11):
            item = BacklogItem(
                project_id=project.id,
                section_id=issues.id,
                title=title,
                source="github",
                state="accepted",
                repository="gntik-ai/falcone",
                issue_number=number,
                issue_labels=[],
            )
            session.add(item)
            items.append(item)
        session.flush()
        ids = [str(item.id) for item in items]
        project_id = str(project.id)
    assert client.get("/api/dashboard/queues").json() == {"items": [], "total": 0}
    created = _post(client, "/projects/falcone/queues", name="Next", items=ids[:2])
    assert created.status_code == 201, created.text
    queue = created.json()
    assert queue["state"] == "draft" and len(queue["entries"]) == 2
    path = f"/queues/{queue['id']}"
    assert _post(client, "/projects/falcone/queues", name="Next", items=[]).status_code == 422
    assert _post(client, "/projects/falcone/queues", name="Dup", items=ids[:1]).status_code == 409
    assert _post(client, "/projects/nothing/queues", name="X", items=ids[2:]).status_code == 404
    assert _post(client, f"{path}/add", items=ids[2:]).json()["counts"]["total"] == 3
    ordered = _post(client, f"{path}/order", items=[ids[2], ids[0], ids[1]])
    assert [entry["title"] for entry in ordered.json()["entries"]] == [
        "Slow search",
        "Expired cookie",
        "Export to CSV",
    ]
    assert _post(client, f"{path}/order", items=ids[:1]).status_code == 409
    assert _post(client, f"{path}/update", name="Soon", at_once=2).json()["at_once"] == 2
    assert _post(client, f"{path}/update", at_once=9).status_code == 422
    removed = _post(client, f"{path}/items/{ids[1]}/remove")
    assert removed.status_code == 200 and removed.json()["counts"]["total"] == 2
    assert _post(client, f"{path}/items/{ids[1]}/remove").status_code == 404
    # The backlog says which queue an item is in.
    listed = client.get("/api/dashboard/items", params={"project": "falcone"}).json()["items"]
    by_title = {item["title"]: item for item in listed}
    assert by_title["Slow search"]["queue"] == {"id": queue["id"], "name": "Soon", "state": "draft"}
    assert by_title["Export to CSV"]["queue"] is None
    assert _post(client, f"{path}/pause").status_code == 409
    assert _post(client, f"{path}/start").json()["state"] == "running"
    assert _post(client, f"{path}/discard").status_code == 409
    assert _post(client, f"{path}/pause").json()["state"] == "paused"
    assert client.get(f"/api/dashboard{path}").json()["name"] == "Soon"
    assert client.get(f"/api/dashboard/queues/{uuid4()}").status_code == 404
    assert client.get("/api/dashboard/queues", params={"project": "falcone"}).json()["total"] == 1
    assert _post(client, f"{path}/discard").status_code == 200
    assert client.get("/api/dashboard/queues").json()["total"] == 0
    # Budgets.
    budgets = client.get("/api/dashboard/budgets").json()
    assert budgets["platform"]["at_once"] is None and budgets["accounts"] == []
    saved = _post(client, "/budgets", scope="project", scope_id=project_id, at_once=2, per_day=10)
    assert saved.status_code == 200 and saved.json()["at_once"] == 2
    assert _post(client, "/budgets", scope="platform", per_day=0).status_code == 422
    assert _post(client, "/budgets", scope="team").status_code == 422
    assert (
        _post(client, "/budgets", scope="project", scope_id=str(uuid4()), at_once=1).status_code
        == 404
    )
    row = next(
        r for r in client.get("/api/dashboard/budgets").json()["projects"] if r["name"] == "falcone"
    )
    assert (row["at_once"], row["per_day"]) == (2, 10)
    client.cookies.clear()
    assert client.get("/api/dashboard/queues").status_code == 401
    assert client.get("/api/dashboard/budgets").status_code == 401


def test_a_queue_of_bugs_goes_on_while_a_run_waits_for_a_decision(world: Any) -> None:
    with world.sessions.begin() as session:
        for key in world.items[:3]:
            session.get_one(BacklogItem, key).issue_labels = [{"name": "bug"}]
    queue = world.queue(0, 1, 2, kind="bugs")
    queue_id = UUID(queue["id"])
    world.queues.start(queue_id)
    assert world.queues.advance() == 1
    assert world.queues.advance() == 0, "one at a time while it works"
    # The first bug's run stands at the administrator's decision: nothing works on it,
    # so the queue goes on with the next bug instead of standing behind the decision.
    world.end(0, "waiting")
    assert world.queues.advance() == 1
    assert world.states(queue["id"]) == [
        ("Expired cookie", "running"),
        ("Export to CSV", "running"),
        ("Slow search", "waiting"),
    ]
    assert world.queues.get(queue_id)["entries"][0]["detail"] == "Awaiting approval"
    assert world.queues.advance() == 0, "one at a time still"
    world.end(1, "succeeded")
    assert world.queues.advance() == 1
    world.end(2, "succeeded")
    world.queues.advance()
    # It has not finished while a decision is still open.
    assert world.queues.get(queue_id)["state"] == "running"
    world.end(0, "succeeded")
    world.queues.advance()
    assert world.queues.get(queue_id)["state"] == "finished"


def test_a_step_that_waits_for_an_account_says_why_each_account_does_not_take_it(
    world: Any,
) -> None:
    # 17 December: reviews waited "for an account that is signed in and free" while the
    # subscription refused its default model; the supervisor could not tell why.
    first = UUID(world.accounts.create(name="claude one", provider="claude")["id"])
    second = UUID(world.accounts.create(name="claude two", provider="claude")["id"])
    for account in (first, second):
        world.accounts.signed_in(account, None)
    run = world.runs.start_account_check(second)
    with world.sessions.begin() as session:
        step = session.scalars(
            select(SandboxStep).where(SandboxStep.run_id == UUID(run["id"]))
        ).one()
        step.account_id, step.provider = None, "claude"
        until = datetime.now(UTC) + timedelta(minutes=40)
        session.get_one(ProviderAccount, first).closed_models = {"": until.isoformat()}
        session.get_one(ProviderAccount, second).paused = True
    said = world.runs.why_no_account(step.id)
    assert said == (
        f"claude one: the provider refuses its default model until {until:%d %b %H:%M} UTC "
        "(a limit of that model; tried again then); claude two: paused"
    )
    assert world.runs.lease(step.id) is None


def test_a_step_waits_for_the_model_its_flow_starts_it_with_not_the_client_s_own(
    world: Any,
) -> None:
    # 17 December: reviews that run on the platform's model for flows waited until the
    # next day, because the subscription refused the client's own model, which the
    # supervisor's turns use and the reviews do not.
    claude = UUID(world.accounts.create(name="claude one", provider="claude")["id"])
    world.accounts.signed_in(claude, None)
    run = world.runs.start_account_check(claude)
    with world.sessions.begin() as session:
        step = session.scalars(
            select(SandboxStep).where(SandboxStep.run_id == UUID(run["id"]))
        ).one()
        step.account_id, step.provider = None, "claude"
        until = datetime.now(UTC) + timedelta(hours=16)
        session.get_one(ProviderAccount, claude).closed_models = {"": until.isoformat()}
        # A call for the refused model that joined the line first.
        earlier = SandboxStep(
            run_id=UUID(run["id"]),
            position=2,
            name="answer",
            state="pending",
            provider="claude",
            attempt=0,
        )
        session.add(earlier)
    assert world.runs.lease(earlier.id) is None
    assert world.runs.lease(step.id) is None
    # Named by its flow, the step is answered, and the refused call ahead does not
    # keep it waiting.
    lease = world.runs.lease(step.id, "sonnet")
    assert lease is not None and lease.account_id == claude
    # A step that started keeps its model as a record; the name in it is what it asked.
    with world.sessions.begin() as session:
        session.get_one(SandboxStep, step.id).input = {
            "model": {"provider": "claude", "model": "opus", "effort": "high"}
        }
    assert world.runs.wanted_model(step.id) == "opus"


def test_a_supervisor_turn_falls_back_to_an_api_key_only_while_the_subscription_is_limited(
    world: Any,
) -> None:
    # 17 December: the administrator let the supervisor answer with Anthropic's key while
    # the Claude subscription refuses its model, and not merely while it is busy.
    claude = UUID(world.accounts.create(name="claude one", provider="claude")["id"])
    world.accounts.signed_in(claude, None)
    key = UUID(world.accounts.create(name="Anthropic key", provider="anthropic")["id"])
    run = world.runs.start_account_check(claude)
    with world.sessions.begin() as session:
        working = session.scalars(
            select(SandboxStep).where(SandboxStep.run_id == UUID(run["id"]))
        ).one()
        # Busy: the subscription takes the turn when it is free, and the key waits.
        working.state, working.account_id = "running", claude
        session.get_one(ProviderAccount, claude).max_concurrent = 1
        step = SandboxStep(
            run_id=UUID(run["id"]),
            position=2,
            name="answer",
            state="pending",
            provider="claude",
            input={"fallback": "api"},
            attempt=0,
        )
        session.add(step)
        api = session.get_one(ProviderAccount, key)
        api.state, api.credential_generation = "ready", 1
    assert world.runs.lease(step.id) is None
    assert (
        "Anthropic key: an API key, taken only while every claude subscription is at its "
        "limit" in world.runs.why_no_account(step.id)
    )
    with world.sessions.begin() as session:
        own = session.get_one(ProviderAccount, claude)
        own.max_concurrent = 2
        until = datetime.now(UTC) + timedelta(hours=19)
        own.closed_models = {"": until.isoformat()}
    lease = world.runs.lease(step.id)
    assert lease is not None and lease.account_id == key and lease.api == "anthropic"
    assert lease.provider == "claude", "the client is Claude Code, paid by the key"
    # A step that does not fall back never takes the key.
    with world.sessions.begin() as session:
        other = SandboxStep(
            run_id=UUID(run["id"]),
            position=3,
            name="answer",
            state="pending",
            provider="claude",
            attempt=0,
        )
        session.add(other)
    assert world.runs.lease(other.id) is None


def test_a_step_sent_back_to_wait_returns_its_call_to_the_line(world: Any) -> None:
    # 17 December: #413's review went back to waiting after it was given the
    # subscription, and its call stayed "out" on it: the line was never empty and the
    # account looked busy with a call it did not have.
    claude = UUID(world.accounts.create(name="claude one", provider="claude")["id"])
    world.accounts.signed_in(claude, None)
    run = world.runs.start_account_check(claude)
    with world.sessions() as session:
        step_id = session.scalars(
            select(SandboxStep.id).where(SandboxStep.run_id == UUID(run["id"]))
        ).one()
    assert world.runs.lease(step_id) is not None
    with world.sessions.begin() as session:
        (ticket,) = session.scalars(select(ModelCall).where(ModelCall.step_id == step_id))
        assert (ticket.state, ticket.account_id) == ("out", claude)
        session.get_one(SandboxStep, step_id).state = "running"
    world.runs.step_again(step_id, "The provider refused it for now.", forgiven=True)
    with world.sessions() as session:
        (ticket,) = session.scalars(select(ModelCall).where(ModelCall.step_id == step_id))
        assert (ticket.state, ticket.account_id, ticket.sent_at) == ("waiting", None, None)
        assert ticket.returned_at is not None, "it keeps its place in the line"
    # Asked again, the same call goes out again.
    assert world.runs.lease(step_id) is not None
    with world.sessions() as session:
        states = list(session.scalars(select(ModelCall.state).where(ModelCall.step_id == step_id)))
    assert states == ["out"]


def test_a_step_given_an_account_that_never_began_does_not_keep_its_call_out(
    world: Any,
) -> None:
    # 17 December: a supervisor turn was given codex two seconds before the line was
    # emptied, and did not start. Asking again, it was told the line was being emptied,
    # while its call stayed out with the account: the line never looked empty.
    codex = UUID(world.accounts.create(name="codex one", provider="chatgpt")["id"])
    world.accounts.signed_in(codex, None)
    run = world.runs.start_account_check(codex)
    with world.sessions() as session:
        step_id = session.scalars(
            select(SandboxStep.id).where(SandboxStep.run_id == UUID(run["id"]))
        ).one()
    assert world.runs.lease(step_id) is not None
    from engineering_control.models import calls

    calls.drain(world.sessions, True)
    assert world.runs.lease(step_id) is None
    with world.sessions() as session:
        (ticket,) = session.scalars(select(ModelCall).where(ModelCall.step_id == step_id))
        assert (ticket.state, ticket.account_id) == ("waiting", None)
