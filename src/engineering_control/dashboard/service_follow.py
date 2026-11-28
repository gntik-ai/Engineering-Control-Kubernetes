"""Following a replacement (S5 of docs/design/replaced-services.md): where each stands,
in one place, and what stands in the way of its cut-over.

Nothing is asked of a model here and nothing is changed: the numbers are those of the
sorting, of the carrying out and of the migration plan, read together. They are shown on
the project's Dashboard, on the page of all projects, and in the daily digest when
something of a replacement changed.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import services
from engineering_control.dashboard.project_records import active_project
from engineering_control.dashboard.service_carry import KINDS, ServiceCarry
from engineering_control.dashboard.service_plan import ServicePlan
from engineering_control.dashboard.service_retire import ServiceRetire
from engineering_control.dashboard.service_sort import ServiceSort
from engineering_control.db.models import (
    ConnectionEvent,
    ProjectConnection,
    ProjectRecord,
    ProjectService,
    ServiceBatch,
    ServiceLine,
    ServiceReplacement,
)

# A file of the code that is a test, by where it lies or how it is named.
TEST: Final = re.compile(
    r"(^|/)(tests?|__tests__|specs?|e2e)/|\.(test|spec)\.[a-z]+$|_test\.(go|py)$|(^|/)test_[^/]*\.py$"
)
TESTS_SHOWN: Final = 20


def _some(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


def tests_of(db: Session, row: Any, service: Any) -> list[str]:
    """The tests among the files of the code that name the service: what holds it to
    what the product needs from it."""
    listed = services.touched(db, row, service)["listed"]["files"]
    return sorted(entry["title"] for entry in listed if TEST.search(str(entry["title"])))


def digest_lines(sessions: sessionmaker[Session], since: datetime) -> list[str]:
    """For the daily digest: what changed of a replacement since then. Nothing where
    nothing did."""
    lines = []
    with sessions() as db:
        for name, message in db.execute(
            select(ProjectRecord.name, ConnectionEvent.message)
            .join(ProjectConnection, ProjectConnection.id == ConnectionEvent.connection_id)
            .join(ProjectRecord, ProjectRecord.id == ProjectConnection.owner_id)
            .where(
                ConnectionEvent.recorded_at > since,
                ConnectionEvent.message.like("The replacement of %"),
            )
            .order_by(ConnectionEvent.recorded_at)
        ):
            lines.append(f"- **{name}**: {message}")
        done: dict[tuple[str, str], int] = {}
        for name, kind in db.execute(
            select(ProjectRecord.name, ServiceBatch.kind)
            .select_from(ServiceLine)
            .join(ServiceBatch, ServiceBatch.id == ServiceLine.batch_id)
            .join(ProjectRecord, ProjectRecord.id == ServiceBatch.project_id)
            .where(ServiceBatch.decided_at > since, ServiceLine.state == "applied")
        ):
            done[name, kind] = done.get((name, kind), 0) + 1
        for (name, kind), count in sorted(done.items()):
            lines.append(
                f"- **{name}**: {KINDS.get(kind, kind).lower()}, "
                f"{_some(count, 'record', 'records')}, by your approval."
            )
    return ["Services being replaced:", *lines] if lines else []


class Following:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        sort: ServiceSort,
        carry: ServiceCarry,
        plan: ServicePlan,
        retire: ServiceRetire,
    ) -> None:
        self.sessions = sessions
        self.sort, self.carry, self.plan, self.retire = sort, carry, plan, retire

    def _one(self, name: str, key: UUID, brief: dict[str, Any]) -> dict[str, Any]:
        sort = self.sort.shown(name, key)["counts"]
        carry = self.carry.shown(name, key)
        plan = self.plan.shown(name, key)
        counts = plan["counts"]
        open_steps = sum(1 for step in plan["steps"] if step["state"] == "open")
        way: list[str] = []
        if sort["to_ask"]:
            way.append(
                _some(sort["to_ask"], "open record names", "open records name")
                + " it and nobody said what "
                + ("it is" if sort["to_ask"] == 1 else "they are")
                + " to it."
            )
        if sort["waiting"]:
            way.append(
                _some(sort["waiting"], "answer", "answers") + " of the sorting wait for you."
            )
        closing = len(carry["close"]["lines"])
        if closing:
            way.append(
                _some(closing, "record that is", "records that are")
                + " work on it "
                + ("is" if closing == 1 else "are")
                + " still open."
            )
        if carry["rewrites"]["marked"]:
            way.append(
                _some(carry["rewrites"]["marked"], "record is", "records are")
                + " still worded by it."
            )
        if not counts["total"]:
            way.append("What it does for the product is not listed.")
        else:
            if counts["nothing"]:
                way.append(
                    _some(counts["nothing"], "capability is", "capabilities are")
                    + f" covered by nothing in {brief['by']}."
                )
            if counts["unknown"]:
                unknown = _some(counts["unknown"], "capability", "capabilities")
                way.append(f"It is not known what covers {unknown}.")
            if counts["planned"]:
                way.append(
                    _some(counts["planned"], "capability is", "capabilities are")
                    + " covered only by work that is not finished."
                )
        if open_steps:
            way.append(
                _some(open_steps, "step", "steps")
                + " of the migration "
                + ("is" if open_steps == 1 else "are")
                + " neither proposed nor set aside."
            )
        if brief["stage"] == "cut_over":
            retirement = self.retire.shown(name, key)
            if retirement["why_not"]:
                way.append("Before it is retired: " + retirement["why_not"])
        if plan["others"]:
            way.append(
                _some(len(plan["others"]), "other project names", "other projects name")
                + " it: "
                + ", ".join(other["project"] for other in plan["others"])
                + "."
            )
        return {
            **brief,
            "readiness": plan["readiness"],
            "capabilities": counts,
            "unsorted": sort["to_ask"],
            "waiting": sort["waiting"] + closing + len(carry["rewrites"]["proposals"]),
            "to_close": closing,
            "steps_open": open_steps,
            "others": plan["others"],
            "in_the_way": way,
            "ready": not way,
        }

    def shown(self, name: str) -> dict[str, Any]:
        """The replacements that touch a project: of its services, with where each
        stands and what is in the way of its cut-over; and those in which it replaces a
        service of another project, with where to look."""
        with self.sessions() as db:
            project = active_project(db, name)
            mine: list[dict[str, Any]] = []
            theirs: list[dict[str, Any]] = []
            ids: set[UUID] = set()
            for row, service in services.active(db, project.id):
                ids |= {service.project_id, row.by_project_id}
            names = dict(
                db.execute(
                    select(ProjectRecord.id, ProjectRecord.name).where(ProjectRecord.id.in_(ids))
                )
                .tuples()
                .all()
            )
            for row, service in services.active(db, project.id):
                tests = tests_of(db, row, service)
                brief = {
                    "id": str(row.id),
                    "connection": str(row.connection_id),
                    "service": service.name,
                    "of": names.get(service.project_id, ""),
                    "by": names.get(row.by_project_id, ""),
                    "stage": row.stage,
                    "says": services.STAGES.get(row.stage, row.stage),
                    "cutover_on": row.cutover_on.isoformat() if row.cutover_on else None,
                    "tests": {"count": len(tests), "files": tests[:TESTS_SHOWN]},
                }
                (mine if service.project_id == project.id else theirs).append(brief)
        return {
            "replacements": [self._one(name, UUID(brief["id"]), brief) for brief in mine],
            "replacing": theirs,
        }

    def everywhere(self) -> dict[str, Any]:
        """Every replacement that stands, of every project."""
        with self.sessions() as db:
            owners = sorted(
                {
                    str(name)
                    for name in db.scalars(
                        select(ProjectRecord.name)
                        .join(
                            ProjectService,
                            ProjectService.project_id == ProjectRecord.id,
                        )
                        .join(
                            ServiceReplacement,
                            ServiceReplacement.service_id == ProjectService.id,
                        )
                        .where(
                            ServiceReplacement.withdrawn_at.is_(None),
                            ProjectRecord.archived_at.is_(None),
                        )
                    )
                }
            )
        return {
            "replacements": [entry for name in owners for entry in self.shown(name)["replacements"]]
        }
