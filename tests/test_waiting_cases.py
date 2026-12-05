"""Everything that waits under Connections and Organize is closed at one word."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import waiting_cases
from engineering_control.dashboard.project_records import ProjectInvalid, ProjectRecords
from engineering_control.dashboard.waiting_cases import WaitingCases, answer_for
from engineering_control.db.base import Base
from engineering_control.db.models import (
    OrganizeLine,
    OrganizeRun,
    ProjectConnection,
    ProjectRecord,
)

STORY, EPIC = str(uuid4()), str(uuid4())


def _place(stands: str, story: str | None = STORY) -> dict[str, Any]:
    return {"op": "place", "item": str(uuid4()), "story": story, "stands": stands}


def _primary(stands: str) -> dict[str, Any]:
    return {"op": "primary", "story": str(uuid4()), "epic": EPIC, "stands": stands}


def test_each_kind_of_case_has_the_answer_that_closes_it() -> None:
    offered = {STORY, EPIC}
    story, epic = ("story", {"story": UUID(STORY)}), ("epic", {"epic": UUID(EPIC)})
    leave, keep = ("leave", {}), ("keep", {})

    def said(action: dict[str, Any], case: str = "", kind: str = "stories_issues") -> list[Any]:
        return [answer_for(kind, case, action, offered, how) for how in waiting_cases.HOWS]

    # What two models chose alike is applied; what one chose alone, only when asked so.
    assert said(_place("settled")) == [story, story, leave]
    assert said(_place("single")) == [leave, story, leave]
    assert said(_place("back")) == [leave, story, leave]
    assert said(_primary("settled"), kind="epics_stories") == [epic, epic, leave]
    assert said(_primary("unchecked"), kind="epics_stories") == [leave, epic, leave]
    # Where the models differ, could not tell or found nothing, the case is left.
    for stands in ("differ", "unclear", "nothing"):
        assert said(_place(stands)) == [leave, leave, leave]
    # What the administrator took back, or what is no longer offered, is never applied.
    assert said(_place("settled"), case="undone") == [leave, leave, leave]
    assert said(_place("settled", story=str(uuid4()))) == [leave, leave, leave]
    assert said(_place("settled", story=None)) == [leave, leave, leave]
    # What takes a link off, closes a record or takes one away is kept, however asked.
    for op in ("unsupported", "epic_link", "epic_of", "retire", "close_story", "split"):
        assert said({"op": op, "story": STORY, "epic": EPIC}, case="link_unrelated") == [keep] * 3
    assert said({"op": "orphaned"}, kind="coverage") == [keep] * 3
    # A part of the documentation in doubt has no proposal: the doubt is left to stand.
    assert said({"op": "cover"}, case="differ", kind="coverage") == [leave] * 3
    # What was written and waits for a word: what nothing spoke against, then what each
    # page lets be made together; never what a model doubted.
    make = ("make", {})
    assert said({"op": "make"}, case="draft_stopped") == [make, make, leave]
    assert said({"op": "make"}, case="draft_single") == [leave, make, leave]
    assert said({"op": "make"}, case="draft_epic") == [leave, leave, leave]
    assert said({"op": "make"}, case="draft_epic", kind="coverage") == [leave, make, leave]
    for case in ("draft_unsupported", "draft_twin", "draft_unclear", "draft_unchecked"):
        assert said({"op": "make"}, case=case, kind="coverage") == [leave] * 3
    # A case of a kind this does not know is left to wait.
    assert said({"op": "created"}) == [None, None, None]


class _Page:
    """A page of Organize as the close sees it: it answers a case as it is told."""

    def __init__(self, sessions: sessionmaker[Session], refuse: set[str] | None = None) -> None:
        self.sessions, self.asked, self.refuse = sessions, [], refuse or set()

    def answer(self, name: str, key: UUID, choice: str, **names: Any) -> dict[str, str]:
        self.asked.append((choice, {k: v for k, v in names.items() if v is not None}))
        if choice in self.refuse:
            raise ProjectInvalid("That cannot be applied as it stands.")
        with self.sessions.begin() as db:
            line = db.get_one(OrganizeLine, key)
            if line.title == "changed since":
                line.state = "skipped"
                return {"id": str(key), "state": "skipped"}
            line.answer = choice
            line.state = "answered" if choice in ("leave", "keep") else "applied"
            if line.state == "applied":
                line.listed = "done"
            return {"id": str(key), "state": line.state}


class _Connections:
    """The page of a connection: its word for all cases, some at a time."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions, self.calls = sessions, 0

    def answer_all(self, name: str, key: UUID, through: Any, *, accept: Any) -> dict[str, int]:
        self.calls += 1
        found = {"accepted": 0, "dismissed": 0, "set_aside": 0, "left": 0, "newer": 0}
        with self.sessions.begin() as db:
            lines = list(
                db.query(OrganizeLine)
                .join(OrganizeRun, OrganizeRun.id == OrganizeLine.run_id)
                .filter(OrganizeRun.connection_id == key, OrganizeLine.state == "open")
                .order_by(OrganizeLine.doubt)
            )
            for line in lines[:2]:
                if accept(line):
                    line.listed, line.state = "done", "applied"
                    found["accepted"] += 1
                else:
                    line.state = "answered"
                    found["dismissed"] += 1
            found["left"] = max(0, len(lines) - 2)
        return found


@pytest.fixture
def world(tmp_path: Path) -> Any:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'waiting.db'}")
    Base.metadata.create_all(engine)
    sessions: sessionmaker[Session] = sessionmaker(engine, expire_on_commit=False)
    projects = ProjectRecords(sessions)
    for name in ("falcone", "falcone-serverless"):
        projects.create(
            name=name,
            display_name=name.title(),
            repository=f"gntik-ai/{name}",
            default_branch="main",
        )

    class World:
        def __init__(self) -> None:
            self.sessions = sessions
            with sessions.begin() as db:
                self.project = db.query(ProjectRecord).filter_by(name="falcone").one().id
                self.peer = db.query(ProjectRecord).filter_by(name="falcone-serverless").one().id
                first, second = sorted((self.project, self.peer), key=lambda key: key.hex)
                link = ProjectConnection(first_id=first, second_id=second, owner_id=self.project)
                db.add(link)
                db.flush()
                self.connection = link.id
                self.runs = {}
                for kind in ("stories_issues", "epics_stories", "coverage", "connection"):
                    run = OrganizeRun(
                        project_id=self.project,
                        kind=kind,
                        state="complete",
                        connection_id=link.id if kind == "connection" else None,
                    )
                    db.add(run)
                    db.flush()
                    self.runs[kind] = run.id
            self.pages = {
                kind: _Page(sessions) for kind in ("stories_issues", "epics_stories", "coverage")
            }
            self.connections = _Connections(sessions)
            self.waiting = WaitingCases(
                sessions,
                self.connections,  # type: ignore[arg-type]
                self.pages["stories_issues"],  # type: ignore[arg-type]
                self.pages["epics_stories"],  # type: ignore[arg-type]
                self.pages["coverage"],  # type: ignore[arg-type]
            )

        def case(
            self,
            kind: str,
            action: dict[str, Any],
            *,
            case: str = "",
            doubt: float = 0.5,
            **more: Any,
        ) -> UUID:
            with sessions.begin() as db:
                line = OrganizeLine(
                    run_id=self.runs[kind],
                    project_id=self.project,
                    listed="needs_you",
                    state="open",
                    case=case or str(action.get("stands") or action["op"]),
                    subject_kind="issues",
                    candidates=[{"id": STORY}, {"id": EPIC}],
                    doubt=doubt,
                    action=action,
                    **more,
                )
                db.add(line)
                db.flush()
                return line.id

        def states(self) -> dict[str, int]:
            found: dict[str, int] = {}
            with sessions() as db:
                for line in db.query(OrganizeLine):
                    found[line.state] = found.get(line.state, 0) + 1
            return found

    return World()


def test_what_waits_in_a_project_is_closed_page_by_page(world: Any) -> None:
    world.case("stories_issues", _place("settled"))
    world.case("stories_issues", _place("differ"))
    world.case("stories_issues", {"op": "unsupported", "item": STORY, "story": STORY})
    world.case("stories_issues", _place("settled"), title="changed since")
    world.case("epics_stories", _primary("settled"))
    world.case("epics_stories", {"op": "epic_link", "story": STORY, "epic": EPIC})
    world.case("coverage", {"op": "cover", "about": STORY}, case="differ")
    world.case("coverage", {"op": "make"}, case="draft_stopped")
    for doubt in (0.3, 0.3, 0.8, 0.6, 0.9):
        world.case("connection", {"op": "link"}, doubt=doubt)

    before = world.waiting.waiting("falcone")
    assert (before["organize"], before["connections"]) == (8, 5)
    assert before["pages"] == {"stories_issues": 4, "epics_stories": 2, "coverage": 2}
    assert before["by_connection"] == [
        {"id": str(world.connection), "peer": "falcone-serverless", "owner": "falcone", "cases": 5}
    ]
    assert waiting_cases.said(before) == (
        "4 under Organize, User Stories and Issues, 2 under Organize, Epics and User "
        "Stories, 2 under Coverage, 5 under the connection with falcone-serverless"
    )
    # The other side of the connection sees its cases too, and nothing of Organize.
    there = world.waiting.waiting("falcone-serverless")
    assert (there["organize"], there["connections"]) == (0, 5)

    did = world.waiting.close("falcone", "agreed")
    assert {key: did[key] for key in ("applied", "closed", "set_aside", "left")} == {
        "applied": 3 + 2,
        "closed": 4 + 3,
        "set_aside": 1,
        "left": 0,
    }
    assert did["after"]["organize"] == did["after"]["connections"] == 0
    assert world.pages["stories_issues"].asked == [
        ("story", {"story": UUID(STORY)}),
        ("leave", {}),
        ("keep", {}),
        ("story", {"story": UUID(STORY)}),
    ]
    assert world.pages["epics_stories"].asked == [("epic", {"epic": UUID(EPIC)}), ("keep", {})]
    assert world.pages["coverage"].asked == [("leave", {}), ("make", {})]
    # A connection's page answers some at a time: it was asked until nothing was left.
    assert world.connections.calls == 3
    assert world.states() == {"applied": 5, "answered": 7, "skipped": 1}


def test_one_section_alone_and_what_cannot_be_applied_as_it_stands(world: Any) -> None:
    world.case("epics_stories", _primary("settled"))
    world.case("connection", {"op": "edit"}, doubt=0.3)
    world.pages["epics_stories"].refuse = {"epic"}
    # Only Organize: the connection's case goes on waiting.
    did = world.waiting.close("falcone", "agreed", ("organize",))
    # What was proposed was refused as it stands, so the case was closed without it.
    assert world.pages["epics_stories"].asked == [("epic", {"epic": UUID(EPIC)}), ("leave", {})]
    assert (did["applied"], did["closed"], did["left"]) == (0, 1, 0)
    assert did["after"]["connections"] == 1 and world.connections.calls == 0
    # Nothing is applied where the word is to leave everything.
    did = world.waiting.close("falcone", "leave", ("connections",))
    assert (did["applied"], did["closed"]) == (0, 1)
    with pytest.raises(ProjectInvalid, match="agreed, proposed or leave"):
        world.waiting.close("falcone", "all")
    with pytest.raises(ProjectInvalid, match="Connections, Organize or both"):
        world.waiting.close("falcone", "agreed", ("planning",))


def test_what_is_left_when_the_time_runs_out_is_said(world: Any) -> None:
    for _ in range(3):
        world.case("stories_issues", _place("settled"))
        world.case("connection", {"op": "link"}, doubt=0.3)
    did = world.waiting.close("falcone", "proposed", seconds=0.0)
    assert (did["applied"], did["closed"], did["left"]) == (0, 0, 6)
    assert world.states() == {"open": 6}
    did = world.waiting.close("falcone", "proposed")
    assert (did["applied"], did["left"]) == (6, 0)
