"""The supervisor carries a replacement of a service (Q25, 15 December 2026).

"One thing I would like is for the supervisor to also take charge of migrating the
services that connect to it. For example, in the case of Falcone Serverless replacing
Knative, and Falcone Workflow replacing Temporal." Until then every step of a replacement
(``docs/design/replaced-services.md``, S0 to S6) waited for the administrator's word on its
page: the sorting of the records that name the old service, the batches that close, label
and rewrite them, the list of what the old service does and what of the new project
covers it, the User Stories for what nothing covers, and the stage.

Here the platform reads by rule what of each replacement waits (``waiting``), which gives
the supervisor a turn of its own (``supervisor/standing.py``), and the supervisor's tools
carry it out with the same calls the replacement's page makes (``act``). What stays the
administrator's is said once, here: saying that a service is replaced and withdrawing it,
the cut-over and the retirement (the stages ``cut_over`` and ``retired``), and taking a
replacement back. A batch that writes to GitHub is decided at once and carried out by the
console's worker that writes to GitHub (``carry_asked``), within half a minute.
"""

from __future__ import annotations

import difflib
from datetime import UTC, date, datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard.planning import PlanningRecords
from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    ProjectNotFound,
    active_project,
)
from engineering_control.dashboard.service_carry import ServiceCarry
from engineering_control.dashboard.service_plan import ServicePlan
from engineering_control.dashboard.service_retire import ServiceRetire
from engineering_control.dashboard.service_sort import MARK_OF, ServiceSort
from engineering_control.dashboard.services import MARKED, STAGES, Services, said_of
from engineering_control.db.models import (
    BacklogItem,
    ProjectConnection,
    ProjectEpic,
    ProjectIssueStory,
    ProjectRecord,
    ProjectService,
    ProjectStoryEpic,
    ProjectUserStory,
    ServiceReplacement,
    SupervisorAction,
    WorkspaceCandidate,
)
from engineering_control.github_app import GitHubApp

# The stages the supervisor moves a replacement between by itself. The cut-over and the
# retirement are the administrator's: they end what the old service does.
ITS_STAGES: Final = ("planned", "migrating", "frozen")
CHECKS: Final = ("sorting", "rewrites", "listing", "covering")
KINDS: Final = ("close", "labels", "reword")
# A run of a check that is under way is not started again.
UNDER_WAY: Final = ("queued", "running", "asking", "waiting", "paused")
TOOL: Final = "carry_out_replacement"
# What the supervisor reads of an Epic or a User Story: its text, cut here.
TEXT_CHARACTERS: Final = 6000
LISTED: Final = 40
# The rewrites of a replacement are read a page at a time, each shown by what it changes:
# their whole texts ran to 350 kB for Temporal (41 of them), and the supervisor's answer is
# cut at 40 kB, before the batch's digest and the steps of the plan.
REWRITES_PAGE: Final = 12
CHANGES_CHARACTERS: Final = 400


def _changes(before: dict[str, Any], after: dict[str, Any]) -> str:
    """What a rewrite changes in a record's text: the lines taken out (-) and put in (+)."""
    lines = [
        line
        for line in difflib.unified_diff(
            str(before.get("text") or "").splitlines(),
            str(after.get("text") or "").splitlines(),
            lineterm="",
            n=0,
        )
        if line[:1] in "+-" and not line.startswith(("+++", "---"))
    ]
    said = "\n".join(lines)
    return said[:CHANGES_CHARACTERS] + (" […cut]" if len(said) > CHANGES_CHARACTERS else "")


def _rewrite_line(proposal: dict[str, Any]) -> dict[str, Any]:
    before = proposal.get("before") or {}
    after = proposal.get("after") or {}
    line = {
        key: proposal.get(key)
        for key in ("id", "kind", "called", "number", "action", "stale", "title", "reason")
    }
    if after.get("title") and after.get("title") != before.get("title"):
        line["new_title"] = after.get("title")
    if proposal.get("belongs") and proposal.get("belongs") != "here":
        line["belongs"] = proposal.get("belongs")
    line["changes"] = _changes(before, after)
    return line


def rewrites_shown(block: dict[str, Any], page: int = 1) -> dict[str, Any]:
    """The rewrites of a replacement as the supervisor reads them: the batch's digest
    first, then one page of them, each by what it changes."""
    proposals = list(block.get("proposals") or [])
    pages = max(1, -(-len(proposals) // REWRITES_PAGE))
    page = min(max(1, page), pages)
    shown = proposals[(page - 1) * REWRITES_PAGE : page * REWRITES_PAGE]
    return {
        "digest": block.get("digest"),
        "count": len(proposals),
        "page": page,
        "pages": pages,
        **{key: block.get(key) for key in ("can_start", "why_not", "failed")},
        "run": {key: (block.get("run") or {}).get(key) for key in ("state", "done", "total")}
        if block.get("run")
        else None,
        "proposals": [_rewrite_line(proposal) for proposal in shown],
        "more": (
            f"get_replacement with rewrites_page {page + 1} shows the next {REWRITES_PAGE}."
            if page < pages
            else None
        ),
        "whole": "get_replacement with rewrite (its id) shows one rewrite's whole text, "
        "before and after.",
    }


def _under_way(run: dict[str, Any] | None) -> bool:
    return bool(run) and str((run or {}).get("state")) in UNDER_WAY


class Migrations:
    """What of a replacement waits, and the supervisor's hand on it."""

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions
        planning = PlanningRecords(sessions)
        self.services = Services(sessions)
        self.sort = ServiceSort(sessions)
        self.carry = ServiceCarry(sessions, planning)
        self.plan = ServicePlan(sessions, planning)
        self.retire = ServiceRetire(sessions, planning, self.carry)

    # --- which replacements --------------------------------------------------------------

    @staticmethod
    def keys(db: Session, project_id: UUID) -> list[tuple[UUID, str, str]]:
        """The replacements in force of services of this project: id, service, stage."""
        rows = db.execute(
            select(ServiceReplacement.id, ProjectService.name, ServiceReplacement.stage)
            .join(ProjectService, ProjectService.id == ServiceReplacement.service_id)
            .join(ProjectConnection, ProjectConnection.id == ServiceReplacement.connection_id)
            .where(
                ProjectService.project_id == project_id,
                ServiceReplacement.withdrawn_at.is_(None),
                ProjectConnection.archived_at.is_(None),
            )
            .order_by(ServiceReplacement.created_at)
        ).all()
        return [(key, str(service), str(stage)) for key, service, stage in rows]

    def _own(self, project: str, key: UUID) -> None:
        with self.sessions() as db:
            record = active_project(db, project)
            if key not in {found for found, _service, _stage in self.keys(db, record.id)}:
                raise ProjectNotFound(str(key))

    # --- what waits ----------------------------------------------------------------------

    def waiting(self, project: str, key: UUID) -> dict[str, Any]:
        """Where one replacement stands and what of it waits for a hand, read by rule. Each
        line of ``waits`` names the tool that carries it out."""
        shown = self.services.shown(project, key)
        stage = str(shown.get("stage") or "")
        sorting = self.sort.shown(project, key)
        carrying = self.carry.shown(project, key)
        plan = self.plan.shown(project, key)
        waits: list[str] = []
        counts = sorting.get("counts") or {}
        if sorting.get("can_start") and not _under_way(sorting.get("run")):
            waits.append(
                f"sorting: {counts.get('unsorted', 0)} record(s) have no place "
                "(run_replacement_check sorting)"
            )
        if counts.get("waiting"):
            waits.append(
                f"sorting: {counts['waiting']} answer(s) wait, the two models differ "
                "(place_replacement_record)"
            )
        if counts.get("together"):
            waits.append(
                f"sorting: {counts['together']} answer(s) both models agreed on wait "
                "(place_replacement_record accept_agreed)"
            )
        if carrying.get("can"):
            for kind, verb in (("close", "close"), ("labels", "label")):
                # A line that cannot be carried out now (an Epic with open work under
                # it) says so on the page and waits for nothing the supervisor can do.
                lines = [
                    line
                    for line in (carrying.get(kind) or {}).get("lines") or []
                    if not line.get("blocked")
                ]
                if lines:
                    waits.append(
                        f"carrying: {len(lines)} line(s) to {verb} (carry_out_replacement {kind})"
                    )
            # A line held by open records under it waits for someone to say what each of
            # them is; once each has a place, the line waits for nothing more here.
            unsaid = {
                entry["id"]
                for line in (carrying.get("close") or {}).get("lines") or []
                if line.get("blocked")
                for entry in line.get("under") or []
            } - self._marked(key)
            if unsaid:
                waits.append(
                    f"carrying: {len(unsaid)} open record(s) under a line to close have no "
                    "place (get_item, then place_replacement_record mark)"
                )
        rewrites = carrying.get("rewrites") or {}
        if rewrites.get("proposals"):
            waits.append(
                f"carrying: {len(rewrites['proposals'])} rewrite(s) to approve "
                "(carry_out_replacement reword)"
            )
        if rewrites.get("can_start") and not _under_way(rewrites.get("run")):
            waits.append(
                f"rewrites: {rewrites.get('to_ask', 0)} record(s) to rewrite "
                "(run_replacement_check rewrites)"
            )
        for check in ("listing", "covering"):
            run = plan.get(check) or {}
            if run.get("can_start") and not _under_way(run.get("run")) and run.get("to_ask"):
                waits.append(
                    f"plan: {run['to_ask']} to ask for {check} (run_replacement_check {check})"
                )
        capabilities = plan.get("capabilities") or []
        bare = [
            entry
            for entry in capabilities
            if entry.get("state") == "kept"
            and entry.get("where") == "nothing"
            and not entry.get("written")
        ]
        if bare:
            waits.append(
                f"plan: {len(bare)} capability(ies) nothing covers, none proposed "
                "(plan_replacement propose)"
            )
        open_steps = [
            entry["step"]
            for entry in plan.get("steps") or []
            if entry.get("state") not in ("written", "dropped")
        ]
        if open_steps:
            waits.append(
                f"plan: {len(open_steps)} step(s) of every migration undecided "
                "(plan_replacement write_step or drop_step)"
            )
        if stage == "planned" and (plan.get("counts") or {}).get("total"):
            waits.append(
                "stage: planned, nothing on the old service is held yet "
                "(set_replacement_stage migrating, when its work is to stop)"
            )
        return {
            "replacement": str(key),
            "service": (shown.get("service") or {}).get("name"),
            "by": shown.get("by_project"),
            "stage": stage,
            "readiness": plan.get("readiness"),
            "capabilities": plan.get("counts"),
            "waits": waits,
        }

    def of_project(self, db: Session, project_id: UUID, name: str) -> list[dict[str, Any]]:
        """What waits of each replacement of a service of the project."""
        found = []
        for key, service, stage in self.keys(db, project_id):
            try:
                found.append(self.waiting(name, key))
            except (ProjectNotFound, ProjectInvalid, ProjectConflict) as error:
                found.append(
                    {
                        "replacement": str(key),
                        "service": service,
                        "stage": stage,
                        "waits": [],
                        "unreadable": str(error)[:200],
                    }
                )
        return found

    # --- reading -------------------------------------------------------------------------

    def read(
        self,
        project: str,
        key: UUID | None = None,
        *,
        rewrites_page: int = 1,
        rewrite: UUID | None = None,
    ) -> dict[str, Any]:
        """One replacement in full, as its page shows it, or the project's replacements.
        Its rewrites come a page at a time, each by what it changes; ``rewrite`` gives one
        of them whole."""
        if key is None:
            with self.sessions() as db:
                record = active_project(db, project)
                return {"replacements": self.of_project(db, record.id, project)}
        self._own(project, key)
        carrying = self.carry.shown(project, key)
        rewrites = carrying.get("rewrites") or {}
        if rewrite is not None:
            found = next(
                (p for p in rewrites.get("proposals") or [] if p.get("id") == str(rewrite)), None
            )
            if found is None:
                raise ProjectNotFound(str(rewrite))
            return {"digest": rewrites.get("digest"), "rewrite": found}
        sorting = self.sort.shown(project, key)
        return {
            **self.waiting(project, key),
            "statement": self.services.shown(project, key),
            "sorting": {
                "counts": sorting.get("counts"),
                "can_start": sorting.get("can_start"),
                "why_not": sorting.get("why_not"),
                "run": sorting.get("run"),
                "waiting": sorting.get("waiting"),
                "together": sorting.get("together"),
            },
            "plan": self.plan.shown(project, key),
            "retirement": {
                key_: value
                for key_, value in self.retire.shown(project, key).items()
                if key_ != "places"
            },
            # Last, as the longest: what is cut of an answer is cut at its end.
            "carrying": {
                **{key_: carrying.get(key_) for key_ in ("can", "why_not", "close", "labels")},
                "stage": carrying.get("stage"),
                "rewrites": rewrites_shown(rewrites, rewrites_page),
            },
        }

    # --- acting --------------------------------------------------------------------------

    def check(self, project: str, key: UUID, which: str) -> dict[str, Any]:
        """Start one of the replacement's runs, as its page's button does."""
        self._own(project, key)
        if which == "sorting":
            return self.sort.start(project, key)
        if which == "rewrites":
            return self.carry.start(project, key)
        if which in ("listing", "covering"):
            return self.plan.start(project, key, which)
        raise ProjectInvalid(f"A check of a replacement is one of {', '.join(CHECKS)}.")

    def place(
        self,
        project: str,
        key: UUID,
        choice: str,
        record: UUID | None,
        place: str | None,
        kind: str | None = None,
    ) -> dict[str, Any]:
        """Take an answer of the sorting, as it was answered or another place, or set it
        aside; or take every answer both models agreed on. ``mark`` says what one record
        is to the service without an answer of the sorting, as the record's own page
        does: what an open record under a line to close is, most of all."""
        self._own(project, key)
        if choice == "accept_agreed":
            return self.sort.accept(project, key)
        if record is None:
            raise ProjectInvalid("Name the record whose answer is taken or set aside.")
        if choice == "mark":
            if kind not in MARKED:
                raise ProjectInvalid("Say which kind of record it is: " + ", ".join(MARKED) + ".")
            if place not in MARK_OF:
                raise ProjectInvalid("Choose what the record is to the service.")
            return self.services.mark(project, key, kind, record, MARK_OF[place])
        return self.sort.decide(project, key, record, choice, place)

    def _marked(self, key: UUID) -> set[str]:
        with self.sessions() as db:
            return {str(record) for (_kind, record) in said_of(db, key)}

    def record(self, key: UUID) -> dict[str, Any]:
        """An Epic or a User Story, read by its id as an Issue is read by ``get_item``: its
        text, whether it is open, and what it is tied to."""
        with self.sessions() as db:
            found: tuple[str, ProjectEpic | ProjectUserStory] | None = None
            epic = db.get(ProjectEpic, key)
            story = None if epic is not None else db.get(ProjectUserStory, key)
            if epic is not None and epic.archived_at is None:
                found = ("epics", epic)
            elif story is not None and story.archived_at is None:
                found = ("stories", story)
            if found is None:
                proposed = self._proposed(db, key)
                if proposed is not None:
                    return proposed
            project = db.get(ProjectRecord, found[1].project_id) if found else None
            if found is None or project is None or project.archived_at is not None:
                raise ProjectNotFound(str(key))
            kind, row = found
            text = row.description or ""
            answer: dict[str, Any] = {
                "id": str(row.id),
                "kind": kind,
                "project": project.name,
                "title": row.title,
                "state": "closed" if row.closed_at else "open",
                "text": text[:TEXT_CHARACTERS] + (" […cut]" if len(text) > TEXT_CHARACTERS else ""),
            }
            if kind == "epics":
                stories = db.execute(
                    select(ProjectUserStory.id, ProjectUserStory.title, ProjectUserStory.closed_at)
                    .join(
                        ProjectStoryEpic,
                        (ProjectStoryEpic.project_id == ProjectUserStory.project_id)
                        & (ProjectStoryEpic.story_id == ProjectUserStory.id),
                    )
                    .where(
                        ProjectStoryEpic.epic_id == row.id, ProjectUserStory.archived_at.is_(None)
                    )
                    .order_by(ProjectUserStory.title)
                    .limit(LISTED)
                ).all()
                answer["user_stories"] = [
                    {"id": str(i), "title": t, "state": "closed" if c else "open"}
                    for i, t, c in stories
                ]
                return answer
            epics = db.execute(
                select(ProjectEpic.id, ProjectEpic.title)
                .join(
                    ProjectStoryEpic,
                    (ProjectStoryEpic.project_id == ProjectEpic.project_id)
                    & (ProjectStoryEpic.epic_id == ProjectEpic.id),
                )
                .where(ProjectStoryEpic.story_id == row.id, ProjectEpic.archived_at.is_(None))
                .order_by(ProjectEpic.title)
            ).all()
            issues = db.execute(
                select(
                    BacklogItem.id, BacklogItem.title, BacklogItem.issue_number, BacklogItem.state
                )
                .join(
                    ProjectIssueStory,
                    (ProjectIssueStory.project_id == BacklogItem.project_id)
                    & (ProjectIssueStory.item_id == BacklogItem.id),
                )
                .where(ProjectIssueStory.story_id == row.id)
                .order_by(BacklogItem.title)
                .limit(LISTED)
            ).all()
            answer["epics"] = [{"id": str(i), "title": t} for i, t in epics]
            answer["issues"] = [
                {"id": str(i), "title": t, "number": n, "state": st} for i, t, n, st in issues
            ]
            return answer

    def _proposed(self, db: Session, key: UUID) -> dict[str, Any] | None:
        """An Epic or a User Story still proposed, as a step of a migration is written:
        it waits on the project's Coverage page for the administrator's word."""
        candidate = db.get(WorkspaceCandidate, key)
        if candidate is None or candidate.kind not in ("epics", "stories"):
            return None
        if candidate.local_id is not None and candidate.local_id != key:
            # Approved since: the record it became.
            return self.record(candidate.local_id)
        project = db.get(ProjectRecord, candidate.project_id)
        if project is None or project.archived_at is not None:
            return None
        text = candidate.description or ""
        return {
            "id": str(candidate.id),
            "kind": candidate.kind,
            "project": project.name,
            "title": candidate.title,
            "state": "proposed",
            "decision": candidate.decision,
            "waits": "A proposal: it becomes a record once the administrator approves it on "
            "the project's Coverage page."
            if candidate.decision == "pending"
            else None,
            "text": text[:TEXT_CHARACTERS] + (" […cut]" if len(text) > TEXT_CHARACTERS else ""),
            "parents": list(candidate.parents or []),
        }

    def planned(
        self,
        project: str,
        key: UUID,
        action: str,
        capabilities: list[UUID] | None = None,
        step: str | None = None,
    ) -> dict[str, Any]:
        """Propose User Stories for what nothing covers, or decide a step every migration
        has: write it as a User Story, or say this migration does not need it."""
        self._own(project, key)
        if action == "propose":
            if not capabilities:
                raise ProjectInvalid("Name the capabilities nothing covers.")
            return self.plan.propose(project, key, capabilities)
        if action in ("write_step", "drop_step"):
            if not step:
                raise ProjectInvalid("Name the step.")
            return self.plan.step(project, key, step, "write" if action == "write_step" else "drop")
        raise ProjectInvalid("The plan of a replacement is proposed or one of its steps decided.")

    def stage(self, project: str, key: UUID, stage: str) -> dict[str, Any]:
        """Move a replacement to another stage, keeping what else was said of it."""
        self._own(project, key)
        if stage not in STAGES:
            raise ProjectInvalid("That is no stage of a replacement.")
        shown = self.services.shown(project, key)
        when = shown.get("cutover_on")
        return self.services.restage(
            project,
            key,
            stage=stage,
            by_service=str(shown.get("by_service") or ""),
            extent=str(shown.get("extent") or "all"),
            capabilities=str(shown.get("capabilities") or ""),
            cutover_on=date.fromisoformat(when) if isinstance(when, str) else when,
            note=str(shown.get("note") or ""),
            bug_severities=shown.get("bug_severities"),
        )

    def stage_of(self, project: str, key: UUID) -> str:
        self._own(project, key)
        return str(self.services.shown(project, key).get("stage") or "")

    def lines(self, project: str, key: UUID, kind: str) -> dict[str, Any]:
        """The lines a batch would carry out now, and the mark they were shown with."""
        self._own(project, key)
        if kind not in KINDS:
            raise ProjectInvalid("A batch closes, labels or rewrites.")
        carrying = self.carry.shown(project, key)
        if kind == "reword":
            block = carrying.get("rewrites") or {}
            return {"lines": block.get("proposals") or [], "digest": block.get("digest")}
        if not carrying.get("can"):
            raise ProjectConflict(str(carrying.get("why_not") or "Nothing is carried out now."))
        block = carrying.get(kind) or {}
        return {"lines": block.get("lines") or [], "digest": block.get("digest")}

    # --- carried out where GitHub is at hand ---------------------------------------------

    async def carry_asked(self, github: GitHubApp | None) -> int:
        """Carry out the batches the supervisor decided and nothing carried out yet: the
        same approval as the page's, with the lines as the supervisor was shown them."""
        with self.sessions() as db:
            asked = list(
                db.scalars(
                    select(SupervisorAction).where(
                        SupervisorAction.tool == TOOL,
                        # Done at once, or accepted by the administrator.
                        SupervisorAction.outcome.in_(("applied", "accepted")),
                    )
                )
            )
            due = [
                (action.id, dict(action.arguments or {}))
                for action in asked
                if (action.result or {}).get("state") == "asked"
            ]
        done = 0
        for action_id, arguments in due:
            try:
                batch = await self.carry.approve(
                    str(arguments["project"]),
                    UUID(str(arguments["replacement"])),
                    str(arguments["kind"]),
                    str(arguments["digest"]),
                    github,
                    [str(entry) for entry in arguments.get("skip") or []],
                    [],
                )
                result = {
                    "state": "carried",
                    "batch": batch.get("id"),
                    "lines": batch.get("states"),
                }
            except (ProjectNotFound, ProjectInvalid, ProjectConflict) as error:
                result = {"state": "refused", "detail": str(error)[:400]}
            with self.sessions.begin() as db:
                action = db.get(SupervisorAction, action_id)
                if action is not None:
                    action.result = {**result, "at": datetime.now(UTC).isoformat()}
            done += 1
        return done
