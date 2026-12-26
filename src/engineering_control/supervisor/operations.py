"""The supervisor's operations role: trouble with the work, noticed and looked at.

Noticing is the platform's and needs no model: a run that failed, a run that makes no
progress, a queue that paused itself. Each becomes an incident, once. What to do about it
is the supervisor's: the platform asks it in a turn of its own, and the supervisor reads
what happened and acts through its tools, which decide by the classes of the study's
section 12.3 what it may do at once (try again, skip an item with a recorded reason,
return an item to its queue, stop a run that holds no work) and what waits for the
administrator (stopping a run that holds work, anything it is not sure about, anything
past a limit). It never approves, publishes or touches a sign-in.

The administrator decides whether the supervisor looks at trouble by itself at all, and
how often within an hour. Switched off, incidents wait in the inbox instead.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from sqlalchemy import String, cast, func, or_, select, tuple_, update
from sqlalchemy.orm import Session, aliased, sessionmaker

from engineering_control.dashboard.project_records import ProjectConflict, ProjectNotFound
from engineering_control.db.models import (
    ModelLine,
    ProjectConnection,
    ProjectRecord,
    ReviewEvidenceJob,
    ReviewFlowRun,
    SandboxRun,
    SandboxStep,
    SupervisorAction,
    SupervisorIncident,
    SupervisorMessage,
    WorkQueue,
    WorkQueueEntry,
)
from engineering_control.flow_library import WORK_KINDS
from engineering_control.sandbox.runs import pause_of
from engineering_control.supervisor import by_rule, following, standing
from engineering_control.supervisor.conversation import Conversation
from engineering_control.supervisor.reviews import destination, inventory

# A step that has waited this long for an account or a sandbox is not just busy.
STALL_MINUTES: Final = 20
# Failures older than this are history, not news: the platform noticed nothing while it
# was away, and does not start on them when it comes back.
NEWS_MINUTES: Final = 60
INCIDENTS_PER_TURN: Final = 5
# How often the supervisor is asked about the same incident before it is left to the
# administrator.
MAX_LOOKS: Final = 2
# A turn of the supervisor's whose sandbox found no place on the node: nothing was looked
# at, so it is no look. The incident is shown to the administrator, whose node it is, and
# goes back to the supervisor once a step has run on the node again, or after this long
# to see whether one can.
NOT_PLACED: Final = ("not_started", "node_low_on_disk")
PLACE_AGAIN: Final = timedelta(hours=1)
NO_PLACE: Final = (
    "The supervisor could not look at this: its turn found no place on the sandbox node. "
    "It is given to the supervisor again once a step has run there, and tried every hour "
    "until then."
)
OPEN: Final = ("open", "looking", "waiting")
# What is no trouble: the supervisor is given a turn of its own for it, after the trouble,
# and nothing of it is put before the administrator while it waits.
OWN_TURN: Final = (following.KIND, standing.KIND)
TITLE: Final = "Supervisor (operations): "

INSTRUCTIONS: Final = """\
The platform noticed the incidents below by itself. Nobody asked you about them: look at \
each one and deal with it. For each incident:
1. Read what happened: get_run for a run (its failed step, its detail and the end of its \
output), get_queue for a queue, get_item for the item.
2. Compare the incident with saved process evidence using get_process_learning. Check whether \
an earlier remedy worked before repeating it. Record the cause and confidence. For a recurring \
problem, use remember_approach for future decisions, propose_flow for a workflow revision, or \
propose_process_issue when a deployable change is needed. Cite the run and check for a prior fix.
3. Act only when acting helps:
   - A cause that passes by itself (an account that was limited, a sandbox that did not \
start, a provider that was overloaded, a client that gave no answer): take the run up \
again where it failed with take_up_run when get_run says it can be (take_up.can), so that \
nothing it did is done twice; otherwise try again from the beginning with retry_run.
   - A cause in the item itself (the implementer said it cannot be done, the reviewer \
stopped the change, the change touched protected files or held a credential): do not try \
again. Skip the item with skip_item when the item is not workable as it is written; \
otherwise leave it and say what would have to change.
   - Something the run's sandbox lacks (a program that could not be started, "No such \
file or directory", "command not found", a toolchain or a version the project asks for, a \
service its tests talk to): installing it is yours, and it is never a reason to pause a \
queue or a project. The platform adds what it knows by itself (rust, go, python312, \
playwright-chromium, postgres, redis, and tmp-room where the cluster ended a step whose \
/tmp was full), tells an agent whose step used more memory than it may to run one heavy \
command at a time (one-at-a-time), and takes the step again; where it did not, take \
the run up with take_up_run and add, or with commands of your own that install it \
(commands, environment, title). The project keeps it for its next runs. Only when what \
is needed cannot be fetched from a host the sandbox reaches, say which host the \
administrator has to let through.
   - The sandbox node was low on disk (node_low_on_disk, or a step that found no place \
on the node): nothing of the run's or the project's. The platform lets go the volumes it \
kept of failed runs by itself. Try the run again once with retry_run, and requeue_item \
what a queue passed over for it; never pause a project for it. If the next run ends the \
same way, tell the administrator that the sandbox node needs room, and leave the queues \
of every project standing until it has.
   - A cause in the project (its tests fail before any change, its repository cannot be \
checked out): do not try again; say what the administrator has to fix. When a queue will \
only repeat the failure, pause it with pause_queue; when several runs of the project \
failed for it, pause the project with pause_project. A project you paused yourself you \
resume with resume_project when the cause is gone.
   - A delivery or the fix of a bug whose rounds of correction ran out while each round \
came closer: grant it more rounds with extend_correction.
   - A run that waits and will never get what it waits for: stop it with cancel_run.
   - When you are not sure, say so in the confidence you give; the tool then asks the \
administrator instead of acting.
4. Close the incident with conclude_incident: your diagnosis in one or two sentences, your \
confidence, and what you did or why you did nothing. Do this for every incident, also \
when a tool answered that an action waits for the administrator.
Then reply with a short report for the administrator: one line per incident, what \
happened, what you did, and what, if anything, they have to do.\
"""


def _when(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _words(value: Any, limit: int = 600) -> str:
    return " ".join(str(value or "").split())[:limit]


def _row(incident: SupervisorIncident, project: ProjectRecord | None) -> dict[str, Any]:
    return {
        "id": str(incident.id),
        "kind": incident.kind,
        "state": incident.state,
        "summary": incident.summary,
        "facts": dict(incident.facts or {}),
        "project": project.name if project else None,
        "project_name": project.display_name if project else None,
        "run_id": str(incident.run_id) if incident.run_id else None,
        "item_id": str(incident.item_id) if incident.item_id else None,
        "turn_run_id": str(incident.turn_run_id) if incident.turn_run_id else None,
        "diagnosis": incident.diagnosis,
        "confidence": incident.confidence,
        "at": _when(incident.created_at),
        "closed_at": _when(incident.closed_at),
    }


class Operations:
    def __init__(self, sessions: sessionmaker[Session], conversation: Conversation) -> None:
        self.sessions = sessions
        self.conversation = conversation
        self.next_review_check: datetime | None = None
        # What happens to the runs, read as a feed, and the moments in it.
        self.following = following.Following(sessions)
        # The projects where the supervisor works without being asked.
        self.standing = standing.Standing()
        # What the platform does there by rule, with no model.
        self.rules = by_rule.Rules(sessions)

    def settings(self) -> dict[str, Any]:
        return dict(self.conversation.definitions.current()["operations"])

    # --- noticing ------------------------------------------------------------------------

    def watch(self, now: datetime | None = None) -> int:
        """Open an incident for each trouble not yet known. Returns how many were opened."""
        now = now or datetime.now(UTC)
        with self.sessions.begin() as session:
            if session.get_bind().dialect.name == "postgresql" and not session.scalar(
                select(func.pg_try_advisory_xact_lock(36815, 0))
            ):
                return 0
            review_alerts = []
            if self.next_review_check is None or now >= self.next_review_check:
                review_alerts = self._reviews(session, now)
                self.next_review_check = now + timedelta(minutes=1)
            # The supervisor follows the runs only where the administrator switched that
            # on, and only when it looks by itself at all: a moment is no trouble, and
            # nothing of it is put before the administrator instead.
            settings = self.settings()
            follows = bool(settings["enabled"] and settings.get("follow"))
            moments = self.following.weigh(session, now, follow=follows)
            if follows:
                moments = [*moments, *self.following.slow(session, now)]
            self.following.passed(session, now)
            found = [
                *self._failed(session, now),
                *self._stalled(session, now),
                *self._paused(session),
                *review_alerts,
                *moments,
                # Work that waits in a project where the supervisor works by itself:
                # only where it looks by itself at all.
                *(self.standing.due(session, now) if settings["enabled"] else []),
            ]
            keys = [(incident.kind, incident.ref) for incident in found]
            known = (
                {
                    (kind, ref)
                    for kind, ref in session.execute(
                        select(SupervisorIncident.kind, SupervisorIncident.ref).where(
                            tuple_(SupervisorIncident.kind, SupervisorIncident.ref).in_(keys)
                        )
                    ).all()
                }
                if keys
                else set()
            )
            opened = 0
            for incident in found:
                if (incident.kind, incident.ref) in known:
                    continue
                known.add((incident.kind, incident.ref))
                session.add(incident)
                opened += 1
            return opened

    @staticmethod
    def _reviews(session: Session, now: datetime) -> list[SupervisorIncident]:
        # Review workers own their retries. These notifications never schedule a paid investigation.
        rows = inventory(now)
        state = rows.c.state
        kind = "review_attention"
        ref = rows.c.source + ":" + func.replace(cast(rows.c.id, String), "-", "") + ":" + state
        attention = (
            "failed",
            "stalled",
            "needs_input",
            "awaiting_decision",
            "proposals",
            "review",
            "held",
            "uncertain",
        )
        # A review of connections that failed is asked again by its own worker, under a
        # record of its own each time: the record a later asking replaced is history,
        # and one failure after another is told once, by the record that stands.
        replaced = (
            (rows.c.source == "review")
            & (rows.c.action == "connections")
            & (state == "failed")
            & ~select(ProjectConnection.id)
            .where(ProjectConnection.review_run_id == rows.c.id)
            .exists()
        )
        # A run of Review evidence that failed and was started again is history: the run
        # that came after it says how the review stands.
        later = aliased(ReviewFlowRun)
        again = (
            (rows.c.source == "review")
            & (rows.c.action == "evidence")
            & (state == "failed")
            & select(later.id)
            .where(
                later.project_id == rows.c.pid,
                later.action == "evidence",
                later.started_at > rows.c.at,
            )
            .exists()
        )
        eligible = (
            (rows.c.source != "sandbox")
            & rows.c.operational
            & state.in_(attention)
            & ~replaced
            & ~again
        )
        current = select(ref).where(eligible)
        session.execute(
            update(SupervisorIncident)
            .where(
                SupervisorIncident.kind == kind,
                SupervisorIncident.state == "waiting",
                SupervisorIncident.ref.not_in(current),
            )
            .values(state="handled", closed_at=now)
            .execution_options(synchronize_session=False)
        )
        recent = now - timedelta(minutes=NEWS_MINUTES)
        query = (
            select(
                rows.c.pid,
                rows.c.id,
                rows.c.source,
                rows.c.action,
                rows.c.title,
                state,
                ref,
                ProjectRecord.name,
            )
            .join(ProjectRecord, ProjectRecord.id == rows.c.pid)
            .where(
                eligible,
                ProjectRecord.archived_at.is_(None),
                or_(
                    state == "stalled",
                    rows.c.at > recent,
                    rows.c.id.in_(
                        select(ReviewFlowRun.id).where(ReviewFlowRun.finished_at > recent)
                    ),
                ),
                ~select(SupervisorIncident.id)
                .where(SupervisorIncident.kind == kind, SupervisorIncident.ref == ref)
                .exists(),
            )
            .order_by(rows.c.at.desc(), rows.c.id)
            .limit(30)
        )
        found = session.execute(query).all()
        # A review of related work says itself why it stands: the inbox says it too.
        why = {
            run_id: " ".join(str(said or "").split())
            for run_id, said in session.execute(
                select(
                    ReviewEvidenceJob.run_id, ReviewEvidenceJob.result["detail"].as_string()
                ).where(
                    ReviewEvidenceJob.run_id.in_(
                        [key for _pid, key, source, *_rest in found if source == "review"]
                    )
                )
            )
        }
        return [
            SupervisorIncident(
                kind=kind,
                ref=reference,
                state="waiting",
                project_id=pid,
                summary=f"{title} in {project}: {status}",
                facts={
                    "review": str(key),
                    "source": source,
                    "action": action,
                    "status": status,
                    "url": destination(project, action),
                    "needs": "administrator",
                    **({"why": why[key][:600]} if why.get(key) else {}),
                },
            )
            for pid, key, source, action, title, status, reference, project in found
        ]

    @staticmethod
    def _failed(session: Session, now: datetime) -> list[SupervisorIncident]:
        runs = session.scalars(
            select(SandboxRun)
            .where(
                SandboxRun.kind.in_(WORK_KINDS),
                SandboxRun.state == "failed",
                SandboxRun.finished_at > now - timedelta(minutes=NEWS_MINUTES),
            )
            .order_by(SandboxRun.finished_at)
            .limit(50)
        ).all()
        found = []
        for run in runs:
            step = session.scalar(
                select(SandboxStep)
                .where(SandboxStep.run_id == run.id, SandboxStep.state == "failed")
                .order_by(SandboxStep.position.desc())
                .limit(1)
            )
            where = f" at the step {step.name}" if step is not None else ""
            found.append(
                SupervisorIncident(
                    kind="run_failed",
                    ref=str(run.id),
                    state="open",
                    summary=_words(
                        f"The run “{run.title}” failed{where}: "
                        f"{run.detail or run.outcome or 'no reason was given'}"
                    ),
                    facts={
                        "run": run.title,
                        "run_kind": run.kind,
                        "outcome": run.outcome,
                        "step": step.name if step is not None else None,
                    },
                    project_id=run.project_id,
                    run_id=run.id,
                    item_id=run.item_id,
                )
            )
        return found

    @staticmethod
    def _stalled(session: Session, now: datetime) -> list[SupervisorIncident]:
        rows = session.execute(
            select(SandboxRun, SandboxStep)
            .join(SandboxStep, SandboxStep.run_id == SandboxRun.id)
            .where(
                SandboxRun.kind.in_(WORK_KINDS),
                SandboxRun.state.in_(("queued", "running")),
                SandboxRun.cancel_requested.is_(False),
                SandboxStep.state == "pending",
                SandboxStep.created_at < now - timedelta(minutes=STALL_MINUTES),
            )
            .order_by(SandboxStep.created_at)
            .limit(50)
        ).all()
        # The line of calls is the administrator's switch: a step that asks a model waits
        # on purpose while it is being emptied, and its wait is counted from the moment
        # the line was let go again.
        line = session.get(ModelLine, 1)
        emptied = bool(line is not None and line.draining)
        let_go = _aware(line.since) if line is not None and line.since is not None else None
        found = []
        for run, step in rows:
            if pause_of(run.data) is not None:
                # Held on purpose: it waits for whoever paused it, not for an account.
                continue
            since = _aware(step.created_at)
            if step.provider is not None:
                if emptied:
                    continue
                if let_go is not None and let_go > since:
                    since = let_go
            minutes = int((now - since).total_seconds() // 60)
            if minutes < STALL_MINUTES:
                continue
            found.append(
                SupervisorIncident(
                    kind="run_stalled",
                    ref=f"{run.id}:{step.position}",
                    state="open",
                    summary=_words(
                        f"The run “{run.title}” has waited {minutes} minutes to start its "
                        f"step {step.name}: {step.detail or 'no reason is known'}"
                    ),
                    facts={
                        "run": run.title,
                        "run_kind": run.kind,
                        "step": step.name,
                        "waiting_for": step.detail,
                    },
                    project_id=run.project_id,
                    run_id=run.id,
                    item_id=run.item_id,
                )
            )
        return found

    @staticmethod
    def _paused(session: Session) -> list[SupervisorIncident]:
        """Queues the platform paused because their items kept failing."""
        queues = session.scalars(
            select(WorkQueue)
            .where(
                WorkQueue.state == "paused",
                WorkQueue.pause_reason.is_not(None),
                WorkQueue.pause_reason.not_like("Paused by the supervisor%"),
            )
            .limit(50)
        ).all()
        found = []
        for queue in queues:
            failed = session.scalar(
                select(func.count())
                .select_from(WorkQueueEntry)
                .where(WorkQueueEntry.queue_id == queue.id, WorkQueueEntry.state == "failed")
            )
            if not failed:
                # Paused by the administrator, with their own reason: not trouble.
                continue
            found.append(
                SupervisorIncident(
                    kind="queue_paused",
                    # A queue that is resumed and pauses again is new trouble.
                    ref=f"{queue.id}:{failed}",
                    state="open",
                    summary=_words(f"The queue “{queue.name}” paused itself: {queue.pause_reason}"),
                    facts={"queue": queue.name, "queue_id": str(queue.id), "failed": failed},
                    project_id=queue.project_id,
                )
            )
        return found

    # --- asking the supervisor -----------------------------------------------------------

    def dispatch(self, now: datetime | None = None) -> UUID | None:
        """Ask the supervisor about the open incidents, in a turn of its own. Not while a
        turn is under way or the administrator waits for an answer, and not more often
        within an hour than the administrator allows. Returns the turn, when one started."""
        now = now or datetime.now(UTC)
        settings = self.settings()
        if not settings["enabled"]:
            return None
        with self.sessions.begin() as session:
            incidents = session.scalars(
                select(SupervisorIncident)
                .where(
                    SupervisorIncident.state == "open",
                    SupervisorIncident.kind.not_in(OWN_TURN),
                )
                .order_by(SupervisorIncident.created_at)
                .limit(INCIDENTS_PER_TURN)
                .with_for_update()
            ).all()
            if not incidents and settings.get("follow"):
                # No trouble waits: the moments of one run, the one that waits longest.
                first = session.scalar(
                    select(SupervisorIncident)
                    .where(
                        SupervisorIncident.state == "open",
                        SupervisorIncident.kind == following.KIND,
                    )
                    .order_by(SupervisorIncident.created_at)
                    .limit(1)
                )
                if first is not None:
                    incidents = session.scalars(
                        select(SupervisorIncident)
                        .where(
                            SupervisorIncident.state == "open",
                            SupervisorIncident.kind == following.KIND,
                            SupervisorIncident.run_id == first.run_id,
                        )
                        .order_by(SupervisorIncident.created_at)
                        .limit(INCIDENTS_PER_TURN)
                        .with_for_update()
                    ).all()
            moments = bool(incidents) and incidents[0].kind == following.KIND
            if not incidents or moments:
                # No trouble waits: the work of one project where the supervisor works by
                # itself. A project that stands paused comes first, since nothing of it
                # moves; then the one that waits longest.
                waiting = list(
                    session.scalars(
                        select(SupervisorIncident)
                        .where(
                            SupervisorIncident.state == "open",
                            SupervisorIncident.kind == standing.KIND,
                        )
                        .order_by(SupervisorIncident.created_at)
                        .with_for_update()
                    )
                )
                waiting.sort(
                    key=lambda incident: (
                        standing.PAUSED not in ((incident.facts or {}).get("reasons") or [])
                    )
                )
                own = waiting[:1]
                if own and moments:
                    # Both wait: turn about. A run that is followed leaves a moment at
                    # every stage, and a queue of runs would otherwise keep the work of
                    # every project standing behind it.
                    last = session.scalar(
                        select(SandboxRun)
                        .where(
                            SandboxRun.kind == "supervisor_turn",
                            SandboxRun.title.like(f"{TITLE}%"),
                        )
                        .order_by(SandboxRun.created_at.desc())
                        .limit(1)
                    )
                    if last is None or not (last.data or {}).get("standing"):
                        incidents = own
                elif own:
                    incidents = own
            if not incidents:
                return None
            asked = session.scalar(
                select(func.count())
                .select_from(SandboxRun)
                .where(
                    SandboxRun.kind == "supervisor_turn",
                    SandboxRun.title.like(f"{TITLE}%"),
                    SandboxRun.created_at > now - timedelta(hours=1),
                )
            )
            if (asked or 0) >= settings["per_hour"]:
                return None
            run = self.conversation.open_turn(
                session,
                title=f"{TITLE}{incidents[0].summary}",
                data={
                    "channel": "operations",
                    "incidents": [str(i.id) for i in incidents],
                    # A turn of the standing order: its report is the digest's, not news.
                    **(
                        {"standing": (incidents[0].facts or {}).get("project")}
                        if incidents[0].kind == standing.KIND
                        else {}
                    ),
                    # Queues that stood still through its turns: its report is news.
                    **(
                        {"stuck": True}
                        if incidents[0].kind == standing.KIND
                        and (incidents[0].facts or {}).get("stuck")
                        else {}
                    ),
                },
            )
            if run is None:
                return None
            for incident in incidents:
                incident.state = "looking"
                incident.turn_run_id = run.id
                incident.facts = {
                    **(incident.facts or {}),
                    "looks": int((incident.facts or {}).get("looks") or 0) + 1,
                }
            listed = "\n".join(f"- {incident.summary}" for incident in incidents)
            asks = (
                "The platform told the supervisor where a run it follows stands"
                if incidents[0].kind == following.KIND
                else "The platform gave the supervisor a turn of its own"
                if incidents[0].kind == standing.KIND
                else "The platform asked the supervisor to look at"
            )
            session.add(
                SupervisorMessage(
                    role="platform",
                    channel="platform",
                    text=f"{asks}:\n{listed}"[:2000],
                    run_id=run.id,
                )
            )
            return run.id

    def asked(self, run_id: UUID) -> str | None:
        """What a turn of the operations role is to look at, as the text it is given. None
        for a turn of the conversation."""
        with self.sessions() as session:
            run = session.get(SandboxRun, run_id)
            wanted = (run.data or {}).get("incidents") if run is not None else None
            if not wanted:
                return None
            incidents = session.scalars(
                select(SupervisorIncident)
                .where(SupervisorIncident.id.in_([UUID(str(value)) for value in wanted]))
                .order_by(SupervisorIncident.created_at)
            ).all()
            if incidents and all(i.kind == standing.KIND for i in incidents):
                # The standing order: what waits in the project, read now.
                return standing.asked(session, incidents[0])
            lines = []
            for incident in incidents:
                project = (
                    session.get(ProjectRecord, incident.project_id) if incident.project_id else None
                )
                ids = [f"incident {incident.id}"]
                if incident.run_id:
                    ids.append(f"run {incident.run_id}")
                if incident.item_id:
                    ids.append(f"item {incident.item_id}")
                if (incident.facts or {}).get("queue_id"):
                    ids.append(f"queue {incident.facts['queue_id']}")
                lines.append(
                    f"- {incident.summary}\n  Project: {project.name if project else 'none'}. "
                    f"Ids: {', '.join(ids)}."
                )
            followed = (
                incidents[0].run_id
                if incidents and all(i.kind == following.KIND for i in incidents)
                else None
            )
        if followed is not None:
            # A run it follows: its record in the fixed, short form goes with the moments.
            try:
                record = json.dumps(self.following.record(followed), indent=1, default=str)
            except ProjectNotFound:
                record = "The run is not there any more."
            return (
                following.INSTRUCTIONS
                + "\n\nThe moments:\n"
                + "\n".join(lines)
                + "\n\nThe run's record:\n"
                + record[:24_000]
            )
        return INSTRUCTIONS + "\n\n" + "\n".join(lines)

    def conclude(
        self, incident_id: UUID, *, diagnosis: str, confidence: str, run_id: UUID | None
    ) -> dict[str, Any]:
        """The supervisor's word on an incident. It is handled, unless something the
        supervisor wanted to do about it waits for the administrator."""
        with self.sessions.begin() as session:
            incident = session.get(SupervisorIncident, incident_id, with_for_update=True)
            if incident is None:
                raise ProjectNotFound(str(incident_id))
            if incident.state not in OPEN:
                raise ProjectConflict("The incident is closed already")
            incident.diagnosis = diagnosis.strip()[:6_000] or None
            incident.confidence = confidence if confidence in ("high", "medium", "low") else None
            if run_id is not None:
                incident.turn_run_id = run_id
            self._close(session, incident)
            project = (
                session.get(ProjectRecord, incident.project_id) if incident.project_id else None
            )
            return _row(incident, project)

    @staticmethod
    def _close(session: Session, incident: SupervisorIncident) -> None:
        pending = (
            session.scalar(
                select(func.count())
                .select_from(SupervisorAction)
                .where(
                    SupervisorAction.run_id == incident.turn_run_id,
                    SupervisorAction.outcome == "pending",
                )
            )
            if incident.turn_run_id is not None
            else 0
        )
        if pending:
            incident.state = "waiting"
            incident.facts = {**(incident.facts or {}), "needs": "decision"}
        else:
            incident.state = "handled"
            incident.closed_at = datetime.now(UTC)

    @staticmethod
    def _not_placed(session: Session, turn: SandboxRun) -> bool:
        """Whether a turn ended because its sandbox found no place on the node: every
        step of it ended that way, so the supervisor's client never ran."""
        if turn.state != "failed":
            return False
        outcomes = session.scalars(
            select(SandboxStep.outcome).where(SandboxStep.run_id == turn.id)
        ).all()
        return bool(outcomes) and all(outcome in NOT_PLACED for outcome in outcomes)

    def _placed_again(self, session: Session, incident: SupervisorIncident) -> bool:
        """Whether an incident left to the administrator only because the supervisor's
        turn found no place goes back to the supervisor: a step has succeeded on the node
        since that turn ended, or it is time to see whether one can."""
        turn = session.get(SandboxRun, incident.turn_run_id) if incident.turn_run_id else None
        if turn is None or not self._not_placed(session, turn):
            return False
        since = turn.finished_at or turn.updated_at
        if since is None:
            return False
        if datetime.now(UTC) - _aware(since) >= PLACE_AGAIN:
            return True
        return (
            session.scalar(
                select(SandboxStep.id)
                .where(SandboxStep.state == "succeeded", SandboxStep.finished_at > since)
                .limit(1)
            )
            is not None
        )

    def settle(self) -> None:
        """Called by the launcher. Incidents whose turn has ended are closed by what the
        supervisor said, or go back to be looked at again, a limited number of times; and
        those that waited for a decision are closed once it is taken."""
        with self.sessions.begin() as session:
            for incident in session.scalars(
                select(SupervisorIncident)
                .where(SupervisorIncident.state.in_(("looking", "waiting")))
                .with_for_update()
            ).all():
                facts = dict(incident.facts or {})
                if incident.state == "waiting":
                    if facts.get("needs") == "decision":
                        self._close(session, incident)
                    elif facts.get("needs") == "administrator" and self._placed_again(
                        session, incident
                    ):
                        incident.state, incident.diagnosis = "open", None
                        incident.facts = {
                            key: value
                            for key, value in facts.items()
                            if key not in ("needs", "looks")
                        }
                    continue
                turn = (
                    session.get(SandboxRun, incident.turn_run_id) if incident.turn_run_id else None
                )
                if turn is not None and turn.state in ("queued", "running"):
                    continue
                if turn is not None and turn.state == "succeeded":
                    # The supervisor answered without closing the incident: its reply
                    # is what it had to say.
                    reply = session.scalar(
                        select(SupervisorMessage.text)
                        .where(
                            SupervisorMessage.run_id == turn.id,
                            SupervisorMessage.role == "supervisor",
                        )
                        .limit(1)
                    )
                    incident.diagnosis = (reply or "The supervisor gave no diagnosis.")[:6_000]
                    self._close(session, incident)
                elif incident.kind == following.KIND:
                    # A moment whose turn gave no answer has passed: it is no trouble
                    # to put before the administrator.
                    incident.state, incident.closed_at = "handled", datetime.now(UTC)
                    incident.diagnosis = following.PASSED
                elif incident.kind == standing.KIND:
                    # Work that still waits is found again at the next look.
                    incident.state, incident.closed_at = "handled", datetime.now(UTC)
                    incident.diagnosis = standing.NO_ANSWER
                elif turn is not None and self._not_placed(session, turn):
                    incident.state = "waiting"
                    incident.facts = {
                        **facts,
                        "needs": "administrator",
                        "looks": max(0, int(facts.get("looks") or 0) - 1),
                    }
                    incident.diagnosis = NO_PLACE
                elif int(facts.get("looks") or 0) >= MAX_LOOKS:
                    incident.state = "waiting"
                    incident.facts = {**facts, "needs": "administrator"}
                    incident.diagnosis = (
                        "The supervisor could not look at this: its turn ended without an answer."
                    )
                else:
                    incident.state = "open"

    # --- the console ---------------------------------------------------------------------

    def listing(
        self, *, everything: bool = False, limit: int = 50, project: str | None = None
    ) -> dict[str, Any]:
        """Incidents, newest first: the ones not closed, or all of them."""
        query = (
            select(SupervisorIncident, ProjectRecord)
            .outerjoin(ProjectRecord, SupervisorIncident.project_id == ProjectRecord.id)
            .order_by(SupervisorIncident.created_at.desc())
            .limit(max(1, min(limit, 200)))
        )
        if project:
            query = query.where(ProjectRecord.name == project)
        if not everything:
            query = query.where(SupervisorIncident.state.in_(OPEN))
        with self.sessions() as session:
            rows = session.execute(query).all()
            return {
                "items": [_row(incident, project) for incident, project in rows],
                "total": len(rows),
                "settings": self.settings(),
            }

    def get(self, incident_id: UUID) -> dict[str, Any]:
        with self.sessions() as session:
            incident = session.get(SupervisorIncident, incident_id)
            if incident is None:
                raise ProjectNotFound(str(incident_id))
            project = (
                session.get(ProjectRecord, incident.project_id) if incident.project_id else None
            )
            return _row(incident, project)

    def inbox(self) -> list[dict[str, Any]]:
        """Incidents that are the administrator's: the supervisor could not look at them,
        or it does not look at trouble by itself. One that waits for a decision is in the
        inbox already, as the action that waits."""
        enabled = self.settings()["enabled"]
        with self.sessions() as session:
            rows = session.execute(
                select(SupervisorIncident, ProjectRecord)
                .outerjoin(ProjectRecord, SupervisorIncident.project_id == ProjectRecord.id)
                .where(SupervisorIncident.state.in_(("open", "waiting")))
                .order_by(SupervisorIncident.created_at)
                .limit(100)
            ).all()
            entries = []
            for incident, project in rows:
                needs = (incident.facts or {}).get("needs")
                if incident.state == "waiting" and needs != "administrator":
                    continue
                if incident.state == "open" and (enabled or incident.kind in OWN_TURN):
                    continue
                entries.append(
                    {
                        "kind": "incident",
                        "project": project.name if project else None,
                        "project_name": project.display_name if project else None,
                        "section": None,
                        "count": 1,
                        "detail": incident.summary,
                        "incident_id": str(incident.id),
                        "run_id": str(incident.run_id) if incident.run_id else None,
                        "queue_id": (incident.facts or {}).get("queue_id"),
                        "diagnosis": incident.diagnosis,
                        # A review that needs a look: where it is, and why it stands.
                        # Where it is is worked out now, so that a notice written
                        # before a page was moved still leads to the review.
                        "url": (
                            destination(project.name, str((incident.facts or {})["action"]))
                            if project is not None and (incident.facts or {}).get("action")
                            else (incident.facts or {}).get("url")
                        )
                        if incident.kind == "review_attention"
                        else None,
                        "reason": (incident.facts or {}).get("why"),
                        "status": (incident.facts or {}).get("status")
                        if incident.kind == "review_attention"
                        else None,
                    }
                )
            return entries

    def dismiss(self, incident_id: UUID) -> dict[str, Any]:
        """The administrator has seen it: nothing more is to be done about it."""
        with self.sessions.begin() as session:
            incident = session.get(SupervisorIncident, incident_id, with_for_update=True)
            if incident is None:
                raise ProjectNotFound(str(incident_id))
            if incident.state not in OPEN:
                raise ProjectConflict("The incident is closed already")
            incident.state = "dismissed"
            incident.closed_at = datetime.now(UTC)
            project = (
                session.get(ProjectRecord, incident.project_id) if incident.project_id else None
            )
            return _row(incident, project)
