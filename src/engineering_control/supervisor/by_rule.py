"""What the platform does in a project by rule, with no model, where the project says so.

Beside the standing order (``standing.py``), which gives the supervisor a turn, a few
things need no judgement at all. Each is one rule, switched on for one project on its
page under "Without asking you" (``dashboard/without_asking.py``), and each is written
down when it did something, as an incident of the kind ``by_rule`` that is closed as it
is made: the supervisor's record and the day's digest show it.

- ``accept_unasked``: an issue that arrived from GitHub and stands as proposed is
  accepted. It is an open issue of the repository either way; accepting it only takes it
  off the administrator's list of things to decide.
- ``work_unasked``: an issue that is an enhancement (its tag, its plan or the
  administrator says so) and stands in no section is put in the section Issues, as a bug
  is put in the section Bugs when its fix is queued. What nobody typed stays where it is,
  for the supervisor to look at.
  A closed issue in no section is given one as well: the one its labels belong to,
  else Bugs for a bug and Issues for every other. Nothing runs on it; the section says
  where it is kept, and the backlog no longer lists it as sorted nowhere.
- ``close_unasked``: a User Story that stands as delivered (every issue of it closed as
  done, and an issue that shows it) is closed, and an Epic whose User Stories are all
  closed is closed. Both are records here: nothing is written to GitHub. Either is left
  alone when closing it would close anything else that is open, or when the
  administrator said of that story that it is not delivered.

Nothing else is closed, taken away or written anywhere by these rules.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import structlog
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, defer, sessionmaker

from engineering_control.dashboard import issue_types
from engineering_control.dashboard.backlog_items import (
    KEPT_AS_CLOSED_BUG,
    KEPT_AS_CLOSED_ISSUE,
    OPEN_STATES,
    route_by_labels,
)
from engineering_control.dashboard.planning_lifecycle import ARCHIVED_DRAFT, PlanningLifecycle
from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    ProjectNotFound,
)
from engineering_control.dashboard.without_asking import AUTONOMY, _read
from engineering_control.db.models import (
    BacklogItem,
    ProjectEpic,
    ProjectRecord,
    ProjectSection,
    ProjectStoryEpic,
    ProjectUserStory,
    ReorgBatch,
    ReorgLine,
    StoryDelivery,
    SupervisorIncident,
)
from engineering_control.engine.library import plan_for_item

LOG = structlog.get_logger(__name__)

KIND: Final = "by_rule"
# The rules are gone through this often: none of them is pressing.
EVERY: Final = timedelta(minutes=5)
# How many records one pass closes in a project at most.
CLOSES_A_PASS: Final = 20
ISSUES: Final = "issues"
BUGS: Final = "bugs"
# How many closed issues one pass sorts in a project at most.
SORTED_A_PASS: Final = 1000
ROUTED_BECAUSE: Final = (
    "An enhancement in no section: put in the section Issues by rule, as the project lets "
    "the platform do."
)


def _lets(project: ProjectRecord) -> dict[str, bool]:
    kept = _read(project.unasked)
    return {name: bool(kept[name]) for name in AUTONOMY}


def accept(db: Session, project: ProjectRecord) -> int:
    """Accept the issues that arrived from GitHub and stand as proposed."""
    waiting = (
        BacklogItem.project_id == project.id,
        BacklogItem.state == "proposed",
        BacklogItem.source == "github",
    )
    count = int(db.scalar(select(func.count()).select_from(BacklogItem).where(*waiting)) or 0)
    if count:
        db.execute(
            update(BacklogItem)
            .where(*waiting)
            .values(state="accepted")
            .execution_options(synchronize_session=False)
        )
    return count


def route(db: Session, project: ProjectRecord) -> int:
    """Put the enhancements that stand in no section in the section Issues, when that
    section has a flow that delivers an item."""
    section = db.scalar(
        select(ProjectSection).where(
            ProjectSection.project_id == project.id, ProjectSection.key == ISSUES
        )
    )
    if (
        section is None
        or not section.flow_key
        or plan_for_item(db, section.flow_key, produced=False, version=section.flow_version) is None
    ):
        return 0
    bugs = issue_types.bugs_with_optional_stories(db, project.id)
    items = list(
        db.scalars(
            select(BacklogItem)
            .options(defer(BacklogItem.description), defer(BacklogItem.classification_reason))
            .where(
                BacklogItem.project_id == project.id,
                BacklogItem.section_id.is_(None),
                BacklogItem.state.in_(OPEN_STATES),
                BacklogItem.issue_number.is_not(None),
                BacklogItem.issue_state.is_distinct_from("closed"),
                BacklogItem.workspace_review.is_distinct_from("planning"),
                BacklogItem.workspace_review.is_distinct_from(ARCHIVED_DRAFT),
                BacklogItem.id.not_in(bugs),
            )
            .limit(5000)
        )
    )
    if not items:
        return 0
    types = issue_types.said(db, project.id, items)
    routed = 0
    for item in items:
        if types.get(item.id, (None, None))[0] != "enhancement":
            continue
        item.section_id = section.id
        item.routed_by = "platform"
        item.routing_reason = ROUTED_BECAUSE
        routed += 1
    return routed


def sort_closed(db: Session, project: ProjectRecord) -> int:
    """Give every closed issue that stands in no section the one its record calls for.

    Nothing runs on a closed issue: its section only says where it is kept. So no model
    reads it. A label that belongs to one section decides, as it does for an issue that
    arrives (``route_by_labels``); otherwise a bug is kept under Bugs, and every other
    issue of the repository under Issues, which is what that section is for."""
    sections = list(
        db.scalars(select(ProjectSection).where(ProjectSection.project_id == project.id))
    )
    by_key = {section.key: section for section in sections}
    if ISSUES not in by_key:
        return 0
    items = list(
        db.scalars(
            select(BacklogItem)
            .options(defer(BacklogItem.description), defer(BacklogItem.classification_reason))
            .where(
                BacklogItem.project_id == project.id,
                BacklogItem.section_id.is_(None),
                BacklogItem.state.not_in(OPEN_STATES),
                BacklogItem.issue_state == "closed",
                BacklogItem.source == "github",
                BacklogItem.issue_number.is_not(None),
                BacklogItem.routed_by.is_distinct_from("administrator"),
                BacklogItem.workspace_review.is_distinct_from("planning"),
                BacklogItem.workspace_review.is_distinct_from(ARCHIVED_DRAFT),
            )
            .order_by(BacklogItem.created_at, BacklogItem.id)
            .limit(SORTED_A_PASS)
        )
    )
    if not items:
        return 0
    types = issue_types.said(db, project.id, items)
    for item in items:
        names = [
            str(entry.get("name") if isinstance(entry, dict) else entry)
            for entry in (item.issue_labels if isinstance(item.issue_labels, list) else [])
        ]
        section, reason = route_by_labels(sections, names)
        if section is None:
            bug = types.get(item.id, (None, None))[0] == "bug"
            section = by_key.get(BUGS) if bug else None
            section = section or by_key[ISSUES]
            reason = KEPT_AS_CLOSED_BUG if section.key == BUGS else KEPT_AS_CLOSED_ISSUE
        item.section_id = section.id
        item.routed_by = "platform"
        item.routing_reason = reason
    return len(items)


def _delivered(db: Session, project: ProjectRecord) -> list[tuple[UUID, str]]:
    """The open User Stories that stand as delivered, with an issue that shows it, and of
    which the administrator did not say that they are not."""
    refused = set(
        db.scalars(
            select(ReorgLine.child_id)
            .join(ReorgBatch, ReorgBatch.id == ReorgLine.batch_id)
            .where(
                ReorgLine.project_id == project.id,
                ReorgBatch.kind == "close",
                ReorgLine.verdict == "wrong",
            )
        )
    )
    return [
        (row.story_id, title)
        for row, title in db.execute(
            select(StoryDelivery, ProjectUserStory.title)
            .join(ProjectUserStory, ProjectUserStory.id == StoryDelivery.story_id)
            .where(
                StoryDelivery.project_id == project.id,
                StoryDelivery.state == "delivered",
                ProjectUserStory.closed_at.is_(None),
                ProjectUserStory.archived_at.is_(None),
            )
            .order_by(ProjectUserStory.title, StoryDelivery.story_id)
        )
        if row.story_id not in refused and (row.evidence or {}).get("linked")
    ]


def _finished(db: Session, project: ProjectRecord) -> list[tuple[UUID, str]]:
    """The open Epics that have User Stories, every one of them closed."""
    open_stories = (
        select(func.count())
        .select_from(ProjectStoryEpic)
        .join(ProjectUserStory, ProjectUserStory.id == ProjectStoryEpic.story_id)
        .where(
            ProjectStoryEpic.project_id == project.id,
            ProjectStoryEpic.epic_id == ProjectEpic.id,
            ProjectUserStory.archived_at.is_(None),
            ProjectUserStory.closed_at.is_(None),
        )
        .correlate(ProjectEpic)
        .scalar_subquery()
    )
    closed_stories = (
        select(func.count())
        .select_from(ProjectStoryEpic)
        .join(ProjectUserStory, ProjectUserStory.id == ProjectStoryEpic.story_id)
        .where(
            ProjectStoryEpic.project_id == project.id,
            ProjectStoryEpic.epic_id == ProjectEpic.id,
            ProjectUserStory.archived_at.is_(None),
            ProjectUserStory.closed_at.is_not(None),
        )
        .correlate(ProjectEpic)
        .scalar_subquery()
    )
    return [
        (key, title)
        for key, title in db.execute(
            select(ProjectEpic.id, ProjectEpic.title)
            .where(
                ProjectEpic.project_id == project.id,
                ProjectEpic.closed_at.is_(None),
                ProjectEpic.archived_at.is_(None),
                open_stories == 0,
                closed_stories > 0,
            )
            .order_by(ProjectEpic.title, ProjectEpic.id)
        )
    ]


def close(sessions: sessionmaker[Session], name: str) -> dict[str, list[str]]:
    """Close the User Stories that were delivered and then the Epics whose User Stories
    are all closed. Returns the titles of what was closed, by kind."""
    lifecycle = PlanningLifecycle(sessions)
    closed: dict[str, list[str]] = {"stories": [], "epics": []}
    for kind, find in (("stories", _delivered), ("epics", _finished)):
        with sessions() as db:
            project = db.scalar(
                select(ProjectRecord).where(
                    ProjectRecord.name == name, ProjectRecord.archived_at.is_(None)
                )
            )
            ready = find(db, project) if project is not None else []
        for key, title in ready[:CLOSES_A_PASS]:
            try:
                impact = lifecycle.preview(name, kind, key, "close")  # type: ignore[arg-type]
                # Closing a record closes what is only its own. What is finished has
                # nothing open under it; were something open by now, it is left alone.
                if any(
                    entry["action"] == "close" and entry["id"] != str(key)
                    for entry in impact["items"]
                ):
                    continue
                lifecycle.confirm(name, kind, key, "close", impact["token"])  # type: ignore[arg-type]
            except (ProjectConflict, ProjectInvalid, ProjectNotFound) as refused:
                LOG.info("close_by_rule_left", kind=kind, record=str(key), why=str(refused)[:200])
                continue
            closed[kind].append(" ".join(str(title).split())[:120])
    return closed


def _some(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _said(did: dict[str, Any]) -> str:
    parts = []
    if did.get("accepted"):
        parts.append(_some(did["accepted"], "issue", "issues") + " from GitHub accepted")
    if did.get("routed"):
        parts.append(
            _some(did["routed"], "enhancement", "enhancements") + " put in the section Issues"
        )
    if did.get("sorted"):
        parts.append(
            _some(did["sorted"], "closed issue", "closed issues")
            + " given the section its labels or its type call for"
        )
    if did.get("stories"):
        parts.append(
            _some(len(did["stories"]), "delivered User Story", "delivered User Stories")
            + " closed ("
            + "; ".join(did["stories"][:5])
            + ")"
        )
    if did.get("epics"):
        parts.append(
            _some(len(did["epics"]), "Epic", "Epics")
            + " closed, every User Story of it being closed ("
            + "; ".join(did["epics"][:5])
            + ")"
        )
    return "; ".join(parts)


class Rules:
    """Goes through the rules for every project that switched one on, a few minutes
    apart."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions
        self._went: datetime | None = None

    def keep(self, now: datetime | None = None, *, force: bool = False) -> int:
        """Apply the rules. Returns in how many projects something was done."""
        now = now or datetime.now(UTC)
        if not force and self._went is not None and now - self._went < EVERY:
            return 0
        self._went = now
        with self.sessions() as db:
            projects = [
                (project.id, project.name, project.display_name, _lets(project))
                for project in db.scalars(
                    select(ProjectRecord).where(ProjectRecord.archived_at.is_(None))
                )
            ]
        touched = 0
        for project_id, name, shown, lets in projects:
            if not any(lets[key] for key in ("accept_unasked", "work_unasked", "close_unasked")):
                continue
            did: dict[str, Any] = {}
            try:
                with self.sessions.begin() as db:
                    project = db.get(ProjectRecord, project_id)
                    if project is None:
                        continue
                    if lets["accept_unasked"]:
                        did["accepted"] = accept(db, project)
                    if lets["work_unasked"]:
                        did["routed"] = route(db, project)
                        did["sorted"] = sort_closed(db, project)
                if lets["close_unasked"]:
                    did.update(close(self.sessions, name))
            except Exception as error:  # noqa: BLE001 - one project must not stop the others
                LOG.warning("by_rule_failed", project=name, error=repr(error)[:300])
                continue
            said = _said(did)
            if not said:
                continue
            touched += 1
            with self.sessions.begin() as db:
                db.add(
                    SupervisorIncident(
                        kind=KIND,
                        ref=f"{project_id}:{now:%Y%m%d%H%M%S}",
                        state="handled",
                        project_id=project_id,
                        summary=f"By rule in {shown or name}: {said}."[:600],
                        facts={
                            "project": name,
                            "accepted": int(did.get("accepted") or 0),
                            "routed": int(did.get("routed") or 0),
                            "sorted": int(did.get("sorted") or 0),
                            "stories": len(did.get("stories") or []),
                            "epics": len(did.get("epics") or []),
                        },
                        diagnosis="Done by the platform by rule; no model was asked.",
                        closed_at=now,
                    )
                )
        return touched


def digest_lines(sessions: sessionmaker[Session], since: datetime) -> list[str]:
    """For the day's digest: what the rules did since then, one line a project."""
    totals: dict[str, dict[str, int]] = {}
    with sessions() as db:
        for facts in db.scalars(
            select(SupervisorIncident.facts).where(
                SupervisorIncident.kind == KIND, SupervisorIncident.created_at > since
            )
        ):
            facts = facts or {}
            mine = totals.setdefault(str(facts.get("project") or "?"), {})
            for key in ("accepted", "routed", "sorted", "stories", "epics"):
                mine[key] = mine.get(key, 0) + int(facts.get(key) or 0)
    lines = []
    for name in sorted(totals):
        mine = totals[name]
        parts = [
            said
            for count, said in (
                (mine["accepted"], "issues accepted"),
                (mine["routed"], "enhancements put in the section Issues"),
                (mine["sorted"], "closed issues given a section"),
                (mine["stories"], "delivered User Stories closed"),
                (mine["epics"], "finished Epics closed"),
            )
            if count
            for said in [f"{count} {said}"]
        ]
        if parts:
            lines.append(f"{name}, by rule: {', '.join(parts)}.")
    return lines
