"""Making queues from a request: the steps of the process that are the platform's.

The supervisor finds the issues a request is about and says in what order and why. What
type each issue is, which of them may be worked on at all, and that a queue holds one
type of work only, is not left to it: these are the steps ``type``, ``admit`` and ``make``
of the process ``make-queue`` (see ``processes.py``), and they are taken here, the same
way every time and with no model.

An issue that is left out is not an error. It is named with the reason, so that the
supervisor can say so and the administrator can see what would have to change.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import bug_section, issue_types, services
from engineering_control.dashboard.backlog_items import OPEN_STATES
from engineering_control.dashboard.project_records import (
    ProjectInvalid,
    active_project,
    paused_refusal,
)
from engineering_control.db.models import (
    BacklogItem,
    ProjectRecord,
    ProjectSection,
    WorkQueue,
    WorkQueueEntry,
)
from engineering_control.engine.library import plan_for_item
from engineering_control.sandbox.queues import KIND_SAYS, KINDS, UNDER_WAY, Queues
from engineering_control.sandbox.runs import is_produced
from engineering_control.supervisor import processes

# The flow each type of work follows, and so the section an issue has to stand in.
BUG_FLOW: Final = "fix-bug"
# Why an issue was left out, by a short name the console and the tests can tell apart.
UNTYPED: Final = "untyped"


def _left(item: BacklogItem, why: str, reason: str) -> dict[str, str]:
    return {"item": str(item.id), "title": item.title[:120], "why": why, "reason": reason}


def _admit(
    db: Session,
    project: ProjectRecord,
    items: list[BacklogItem],
    types: dict[UUID, tuple[str | None, str | None]],
) -> tuple[dict[str, list[BacklogItem]], list[dict[str, str]]]:
    """The issues that may be worked on, by the type of queue they go into, and the ones
    that are left out with the reason. A bug that is admitted is put in the section Bugs,
    as it is when its fix is started by hand."""
    elsewhere: dict[UUID, str] = {}
    for queued, queue_name in db.execute(
        select(WorkQueueEntry.item_id, WorkQueue.name)
        .join(WorkQueue, WorkQueueEntry.queue_id == WorkQueue.id)
        .where(
            WorkQueueEntry.item_id.in_([item.id for item in items]),
            WorkQueue.state.in_(UNDER_WAY),
            WorkQueueEntry.state.in_(("waiting", "running")),
        )
    ):
        elsewhere[queued] = queue_name
    sections = {
        section.id: section
        for section in db.scalars(
            select(ProjectSection).where(ProjectSection.project_id == project.id)
        )
    }
    engine = bug_section._engine(db, project)
    records = bug_section._records(db, project)
    fixes = bug_section._runs(db, project)
    admitted: dict[str, list[BacklogItem]] = {kind: [] for kind in KINDS}
    left: list[dict[str, str]] = []
    for item in items:
        kind, _by = types[item.id]
        if item.state not in OPEN_STATES or item.issue_state == "closed":
            left.append(_left(item, "closed", "It is not open any more."))
        elif item.id in elsewhere:
            left.append(
                _left(item, "queued", f"It is in the queue “{elsewhere[item.id]}” already.")
            )
        elif item.workspace_review not in (None, "approved"):
            left.append(_left(item, "unapproved", "It waits for approval or synchronization."))
        elif kind is None:
            left.append(
                _left(
                    item,
                    UNTYPED,
                    "Nobody has said whether it is a bug or an enhancement, and no tag of "
                    "the issue says so. It can be said on the issue, or two models can be "
                    "asked on the project's Queue page.",
                )
            )
        elif held := services.hold(db, item):
            left.append(_left(item, "held", str(held)))
        elif kind == "bug":
            refused = engine["refused"] or bug_section.why_no_fix(
                item,
                records.get(item.id),
                bug_section.fix_of(item, fixes.get(item.id)),
                engine["confirms"],
            )
            if refused:
                left.append(_left(item, "bug_not_ready", str(refused)))
                continue
            bug_section.BugSection._to_section(db, project, item)
            admitted["bugs"].append(item)
        else:
            section = sections.get(item.section_id) if item.section_id else None
            if section is None or section.flow_key == BUG_FLOW:
                left.append(
                    _left(
                        item,
                        "unrouted",
                        "It stands in no section whose flow delivers work: route it first.",
                    )
                )
            elif (
                plan_for_item(
                    db, section.flow_key, produced=is_produced(item), version=section.flow_version
                )
                is None
            ):
                left.append(
                    _left(item, "no_flow", f"The section {section.name} has no flow that can run.")
                )
            else:
                admitted["enhancements"].append(item)
    return admitted, left


def make(
    sessions: sessionmaker[Session],
    queues: Queues,
    project_name: str,
    *,
    name: str,
    reason: str,
    entries: list[tuple[UUID, str]],
    administrator_starts: bool = False,
) -> dict[str, Any]:
    """Make the queues a request calls for: one of bugs, one of enhancements, or both,
    each in the order the issues were given. Returns the queues that were made, drafts
    that nothing runs from until they are started, and the issues that were left out."""
    if not entries:
        raise ProjectInvalid("A queue needs at least one item")
    order = [key for key, _reason in entries]
    if len(set(order)) != len(order):
        raise ProjectInvalid("An item can be in a queue only once")
    with sessions.begin() as db:
        project = active_project(db, project_name, lock=True)
        if refusal := paused_refusal(project):
            raise ProjectInvalid(refusal)
        found = {
            item.id: item
            for item in db.scalars(select(BacklogItem).where(BacklogItem.id.in_(order)))
        }
        if any(key not in found or found[key].project_id != project.id for key in order):
            raise ProjectInvalid("A queue holds items of its own project only")
        items = [found[key] for key in order]
        # The step "type": a tag of the issue decides, and nothing is guessed here.
        types = issue_types.said(db, project.id, items)
        # The step "admit".
        admitted, left = _admit(db, project, items, types)
        said = {
            str(item.id): {"type": types[item.id][0], "by": types[item.id][1]} for item in items
        }
    kinds = [kind for kind in KINDS if admitted[kind]]
    if not kinds:
        raise ProjectInvalid(
            "None of these issues can be queued. "
            + " ".join(f"“{entry['title']}”: {entry['reason']}" for entry in left[:5])
        )
    # The step "make": one queue a type, each a draft.
    reasons = dict(entries)
    made = []
    for kind in kinds:
        queue = queues.create(
            project_name,
            name=name if len(kinds) == 1 else f"{name}: {KIND_SAYS[kind].lower()}"[:120],
            item_ids=[item.id for item in admitted[kind]],
            proposed_by="supervisor",
            reason=reason,
            reasons={item.id: reasons[item.id] for item in admitted[kind]},
            kind=kind,
            administrator_starts=administrator_starts,
        )
        made.append(
            {
                "queue": queue["id"],
                "name": queue["name"],
                "kind": kind,
                "says": KIND_SAYS[kind],
                "state": queue["state"],
                "items": queue["counts"]["total"],
                "administrator_starts": administrator_starts,
            }
        )
    return {
        "process": processes.MAKE_QUEUE.key,
        "queues": made,
        "left_out": left,
        "types": said,
    }
