"""Everything that waits for the administrator under Connections and Organize, closed at
one word.

The runs of Organize, of Coverage and of a connection put before the administrator what
they could not settle by themselves, one case at a time. Some days that is hundreds.
This closes them together, each case answered as its page would answer it alone:

``agreed``    what two models proposed alike, and that adds or corrects, is applied; every
              other case is closed without changing a record.
``proposed``  what a case proposes is applied also where one model alone proposed it or
              nobody checked it, as long as it adds or corrects and nothing spoke against it.
``leave``     nothing is applied: every case is closed without changing a record.

What takes a link off, closes a record or takes one away is never applied here, in any
of the three: those stay with the administrator, as do what is written to GitHub and
what cannot be undone. Such a case is closed by keeping what is there.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import connection_lines, organize, organize_create
from engineering_control.dashboard import coverage as coverage_page
from engineering_control.dashboard.connections import Connections
from engineering_control.dashboard.coverage import CoverageRun
from engineering_control.dashboard.organize_epics import EpicsRun
from engineering_control.dashboard.organize_issues import IssuesRun
from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    ProjectNotFound,
    active_project,
)
from engineering_control.db.models import (
    OrganizeLine,
    OrganizeRun,
    ProjectConnection,
    ProjectRecord,
)

HOWS: Final = ("agreed", "proposed", "leave")
SECTIONS: Final = ("connections", "organize")
# The runs behind the pages of Organize, and what each page is called.
KINDS: Final = {
    "stories_issues": "Organize, User Stories and Issues",
    "epics_stories": "Organize, Epics and User Stories",
    "coverage": "Coverage",
}
# How long one word may work before it says what is left.
SECONDS: Final = 600.0
# How a model's choice has to stand for it to be applied: two models alike, checked; or
# anything a model chose that the other did not speak against.
AGREED: Final = frozenset({"settled"})
UNOPPOSED: Final = frozenset({"settled", "texts", "unchecked", "back", "single"})
# What was written and waits only for a word: where two models found nothing against it,
# and what each page lets the administrator make together.
DRAFT_AGREED: Final = frozenset({"draft_stopped"})
DRAFTS: Final = {
    "stories_issues": frozenset(organize_create.GROUPS["drafts"][0]),
    "epics_stories": frozenset(organize_create.GROUPS["drafts"][0]),
    "coverage": frozenset(coverage_page.GROUPS["drafts"][0]),
}
# The answer that closes a case of each kind and changes no record.
KEEPS: Final = {
    "place": "leave",
    "unsupported": "keep",
    "primary": "leave",
    "epic_of": "keep",
    "epic_link": "keep",
    "make": "leave",
    "retire": "keep",
    "close_story": "keep",
    "split": "keep",
    "cover": "leave",
    "orphaned": "keep",
}


def answer_for(
    kind: str, case: str, action: dict[str, Any], offered: set[str], how: str
) -> tuple[str, dict[str, Any]] | None:
    """The answer that closes a case, and what it names. Nothing where the case is of a
    kind this does not know: it is left to wait."""
    op = str(action.get("op"))
    if op not in KEEPS:
        return None
    keep: tuple[str, dict[str, Any]] = (KEEPS[op], {})
    if how == "leave":
        return keep
    stands = AGREED if how == "agreed" else UNOPPOSED
    if op in ("place", "primary"):
        named = "story" if op == "place" else "epic"
        chosen = action.get(named)
        # What the administrator took back once is never applied again by a word for many.
        if case == "undone" or not chosen or str(chosen) not in offered:
            return keep
        if str(action.get("stands")) not in stands:
            return keep
        return named, {named: UUID(str(chosen))}
    if op == "make":
        made = DRAFT_AGREED if how == "agreed" else DRAFTS.get(kind, DRAFT_AGREED)
        return ("make", {}) if case in made else keep
    return keep


def counted(db: Session, project: UUID) -> dict[str, Any]:
    """What waits for the administrator in a project: the cases of each page of Organize,
    and those of each of its connections."""
    pages = dict.fromkeys(KINDS, 0)
    for kind, count in db.execute(
        select(OrganizeRun.kind, func.count())
        .select_from(OrganizeLine)
        .join(OrganizeRun, OrganizeRun.id == OrganizeLine.run_id)
        .where(
            OrganizeRun.project_id == project,
            OrganizeRun.connection_id.is_(None),
            OrganizeLine.listed == "needs_you",
            OrganizeLine.state == "open",
        )
        .group_by(OrganizeRun.kind)
    ):
        if kind in pages:
            pages[kind] = int(count)
    connections = []
    for row in db.scalars(
        select(ProjectConnection)
        .where(
            (ProjectConnection.first_id == project) | (ProjectConnection.second_id == project),
            ProjectConnection.archived_at.is_(None),
        )
        .order_by(ProjectConnection.created_at, ProjectConnection.id)
    ):
        waits = connection_lines.counts(db, row.id)["needs_you"]
        if not waits:
            continue
        other = row.second_id if row.first_id == project else row.first_id
        peer, owner = db.get(ProjectRecord, other), db.get(ProjectRecord, row.owner_id)
        connections.append(
            {
                "id": str(row.id),
                "peer": peer.name if peer else str(other),
                "owner": owner.name if owner else "",
                "cases": waits,
            }
        )
    return {
        "organize": pages["stories_issues"] + pages["epics_stories"] + pages["coverage"],
        "pages": pages,
        "connections": sum(entry["cases"] for entry in connections),
        "by_connection": connections,
    }


def said(found: dict[str, Any]) -> str:
    """What waits, in a sentence."""
    parts = [
        f"{count:,} under {KINDS[kind]}" for kind, count in found["pages"].items() if count
    ] + [
        f"{entry['cases']:,} under the connection with {entry['peer']}"
        for entry in found["by_connection"]
    ]
    return ", ".join(parts) if parts else "nothing"


class WaitingCases:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        connections: Connections,
        issues: IssuesRun,
        epics: EpicsRun,
        coverage: CoverageRun,
    ) -> None:
        self.sessions = sessions
        self.connections = connections
        self.issues = issues
        self.epics = epics
        self.coverage = coverage

    def waiting(self, name: str) -> dict[str, Any]:
        with self.sessions() as db:
            return counted(db, active_project(db, name).id)

    def close(
        self,
        name: str,
        how: str,
        sections: tuple[str, ...] = SECTIONS,
        *,
        seconds: float = SECONDS,
    ) -> dict[str, Any]:
        """Close what waits in the project under the sections named. Says what was
        applied, what was closed without a change, what was set aside because its
        records had changed, and what is left where the time ran out."""
        if how not in HOWS:
            raise ProjectInvalid("Say how: agreed, proposed or leave.")
        wanted = tuple(section for section in SECTIONS if section in sections)
        if not wanted:
            raise ProjectInvalid("Name Connections, Organize or both.")
        before = self.waiting(name)
        until = time.monotonic() + seconds
        found = {"applied": 0, "closed": 0, "set_aside": 0}
        if "connections" in wanted:
            for entry in before["by_connection"]:
                self._connection(name, UUID(entry["id"]), how, until, found)
        if "organize" in wanted:
            for kind in KINDS:
                self._page(name, kind, how, until, found)
        organize.forget(name)
        after = self.waiting(name)
        left = sum(after[section] for section in wanted)
        return {
            **found,
            "left": left,
            "how": how,
            "sections": list(wanted),
            "before": before,
            "after": after,
        }

    # -- a connection ---------------------------------------------------------------------

    def _connection(
        self, name: str, key: UUID, how: str, until: float, found: dict[str, int]
    ) -> None:
        """The cases of one connection, through the word its page has for all of them."""
        agreed = connection_lines.DOUBT["both"]

        def accept(line: OrganizeLine) -> bool:
            # What the administrator took back is not applied again here.
            if line.undone_at is not None:
                return False
            return how == "proposed" or (how == "agreed" and line.doubt <= agreed)

        through = datetime.now(UTC)
        while time.monotonic() < until:
            try:
                did = self.connections.answer_all(name, key, through, accept=accept)
            except (ProjectConflict, ProjectInvalid, ProjectNotFound):
                return
            found["applied"] += did["accepted"]
            found["closed"] += did["dismissed"]
            found["set_aside"] += did["set_aside"]
            if not did["left"] or not (did["accepted"] + did["dismissed"] + did["set_aside"]):
                return

    # -- a page of Organize ---------------------------------------------------------------

    def _page(self, name: str, kind: str, how: str, until: float, found: dict[str, int]) -> None:
        with self.sessions() as db:
            project = active_project(db, name)
            lines = [
                (
                    line.id,
                    line.case,
                    dict(line.action or {}),
                    line.candidates or [],
                    line.undone_at is not None,
                )
                for line in db.scalars(
                    select(OrganizeLine)
                    .where(
                        organize.lines_where(project.id, kind),
                        OrganizeLine.listed == "needs_you",
                        OrganizeLine.state == "open",
                    )
                    .order_by(OrganizeLine.created_at, OrganizeLine.id)
                )
            ]
        for key, case, action, candidates, undone in lines:
            if time.monotonic() >= until:
                return
            offered = {str(entry.get("id")) for entry in candidates if isinstance(entry, dict)}
            # What the administrator took back is not applied again here.
            answer = answer_for(kind, case, action, offered, "leave" if undone else how)
            if answer is None:
                continue
            choice, names = answer
            keep = KEEPS[str(action.get("op"))]
            state = self._answer(name, kind, key, choice, names)
            if state is None and choice != keep:
                # What was proposed cannot be applied as it stands: the case is closed
                # without it.
                choice, state = keep, self._answer(name, kind, key, keep, {})
            if state is None:
                continue
            if state == "skipped":
                found["set_aside"] += 1
            elif choice == keep:
                found["closed"] += 1
            else:
                found["applied"] += 1

    def _answer(
        self, name: str, kind: str, key: UUID, choice: str, names: dict[str, Any]
    ) -> str | None:
        """One case answered as its page answers it. Nothing where it was refused."""
        try:
            if kind == "stories_issues":
                return self.issues.answer(name, key, choice, story=names.get("story"))["state"]
            if kind == "epics_stories":
                return self.epics.answer(name, key, choice, epic=names.get("epic"))["state"]
            return self.coverage.answer(name, key, choice)["state"]
        except (ProjectConflict, ProjectInvalid, ProjectNotFound):
            return None
