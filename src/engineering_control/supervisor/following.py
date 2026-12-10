"""The supervisor follows every run: what the platform tells it, and when it is asked.

Every change of a run is written as it happens (``RunEvent``, by ``sandbox/runs.py``). The
platform reads that feed here, without a model, and says which events are moments the
supervisor is given a turn for: the end of a stage, an answer that is not the expected one,
and what a rule says looks wrong (more rounds than runs of the flow use, a step far longer
than usual). A moment is an incident of the kind ``run_moment``; the turns, their limit an
hour and their record are the operations role's.

A turn for every event of every run would cost more than the runs. Events are all kept;
moments are few; and one that was not looked at while it mattered is closed, said so.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any, Final
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard.project_records import ProjectNotFound
from engineering_control.db.models import (
    BacklogItem,
    ProjectRecord,
    RunAmendment,
    RunEvent,
    SandboxRun,
    SandboxStep,
    SupervisorAction,
    SupervisorIncident,
    WorkQueue,
    WorkQueueEntry,
)
from engineering_control.engine import stages
from engineering_control.engine.document import Document
from engineering_control.engine.records import FlowRecords
from engineering_control.flow_library import WORK_KINDS
from engineering_control.models import calls
from engineering_control.sandbox.runs import pause_of

KIND: Final = "run_moment"
# How many events are weighed in one pass, and how long they are kept.
READ: Final = 300
EVENTS_KEPT: Final = timedelta(days=30)
# A moment nobody looked at for this long has passed: the run went on.
PASSED_AFTER: Final = timedelta(minutes=45)
PASSED: Final = (
    "Not looked at: the supervisor's turns of the hour were used, or it does not look by "
    "itself, and the run went on."
)
# What "usual" is read from: the last runs of the same flow that ended well, when there
# are enough of them.
USUAL_RUNS: Final = 30
USUAL_LEAST: Final = 5
# A step that has run this many times its usual length, and at least this long.
SLOW_TIMES: Final = 3
SLOW_LEAST: Final = timedelta(minutes=15)
# What happens to a run beside its steps: said in its record after them.
AFTER_THE_STEPS: Final = (
    "progress",
    "back",
    "waits",
    "decided",
    "finished",
    "paused",
    "went_on",
    "taken_up",
)

INSTRUCTIONS: Final = """\
You follow the run below. Nobody asked you about it: the platform tells you where it \
stands because it reached a moment that matters (the end of a stage, an answer that is not \
the expected one, or a rule that says it looks wrong). The run's record is given in a fixed, \
short form; read more with get_run (the end of a step's output) only where the record does \
not say enough.
1. Say what you see, from the run's own record: is it going as a run of this flow should? \
Name the step and the answer you rest on.
2. Act only when acting helps, and with the lightest thing that does:
   - What the next step should know and is not told: add_run_note. A note is information \
for the one that works. It never says how a step is to decide.
   - A run that should not go on until the administrator has looked: pause_run, with the \
reason. The step under way ends as it began; nothing is lost.
   - A queue that will repeat what went wrong: pause_queue.
   - A run that should stop: cancel_run. It waits for the administrator when the run \
holds work.
   - A task of this run that should work differently, be passed, or be gone back to: \
amend_run. It changes this one run from its next step on, is checked like a flow that is \
saved, and can be taken back. Within what the flow gives it holds at once; more minutes or \
rounds, another model, and which steps the run takes wait for the administrator.
   - A step that says its sandbox lacks something (a browser, a database, a tool): what \
the platform knows by name it adds by itself and takes the step again, and the record \
says so. For anything else, amend_run with put_before and the task workspace.provide adds \
it for this run; the sandbox image is not changed.
   - A flow that should be different for the runs to come: propose_flow. A change of one \
run that helped is worth proposing.
   You never approve, publish, merge or deploy.
3. Close each moment with conclude_incident: what you see in one or two sentences, your \
confidence, and what you did or why nothing was needed. A run that goes as it should is \
closed with "as expected" and no action.
Then reply with a short report: one line for the run, and what, if anything, the \
administrator has to do.\
"""


def _when(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _words(value: Any, limit: int = 600) -> str:
    return " ".join(str(value or "").split())[:limit]


def _flow_key(run: SandboxRun) -> str:
    flow = (run.data or {}).get("flow")
    return str(flow.get("key") or "") if isinstance(flow, dict) else ""


class Following:
    def __init__(self, sessions: sessionmaker[Session], documents: Any = None) -> None:
        self.sessions = sessions
        self.documents = documents or FlowRecords(sessions).document
        self._pruned: datetime | None = None

    def _document(self, run: SandboxRun) -> Document | None:
        return stages.flow_document(run.kind, dict(run.data or {}), self.documents)

    # --- what is usual for the runs of a flow --------------------------------------------

    @staticmethod
    def _like(session: Session, run: SandboxRun) -> list[UUID]:
        """The last runs of the same flow of the same project that ended well."""
        key = _flow_key(run)
        found = session.scalars(
            select(SandboxRun)
            .where(
                SandboxRun.kind == run.kind,
                SandboxRun.project_id == run.project_id,
                SandboxRun.state == "succeeded",
                SandboxRun.id != run.id,
            )
            .order_by(SandboxRun.finished_at.desc())
            .limit(USUAL_RUNS * 3)
        ).all()
        return [other.id for other in found if _flow_key(other) == key][:USUAL_RUNS]

    def usual_rounds(self, session: Session, run: SandboxRun) -> tuple[int, int] | None:
        """The most rounds one of those runs used, and how many runs that is read from.
        None when they are too few to say what is usual."""
        like = self._like(session, run)
        if len(like) < USUAL_LEAST:
            return None
        most: dict[UUID, int] = {}
        for run_id, given in session.execute(
            select(SandboxStep.run_id, SandboxStep.input).where(SandboxStep.run_id.in_(like))
        ):
            used = (given or {}).get("round")
            if isinstance(used, int):
                most[run_id] = max(most.get(run_id, 1), used)
        return max(most.values(), default=1), len(like)

    def usual_seconds(self, session: Session, run: SandboxRun, step: str) -> float | None:
        """How long a step of that name usually takes in those runs."""
        like = self._like(session, run)
        if len(like) < USUAL_LEAST:
            return None
        took = [
            (_aware(ended) - _aware(began)).total_seconds()
            for began, ended in session.execute(
                select(SandboxStep.started_at, SandboxStep.finished_at).where(
                    SandboxStep.run_id.in_(like),
                    SandboxStep.name == step,
                    SandboxStep.state == "succeeded",
                    SandboxStep.started_at.is_not(None),
                    SandboxStep.finished_at.is_not(None),
                )
            )
        ]
        return float(median(took)) if len(took) >= USUAL_LEAST else None

    # --- the feed, weighed ---------------------------------------------------------------

    def weigh(self, session: Session, now: datetime, *, follow: bool) -> list[SupervisorIncident]:
        """Look at what happened to the runs since the last pass. Every event is said to
        be weighed, with the task and the stage it belongs to; the moments among them are
        returned as incidents, when the supervisor follows the runs."""
        events = session.scalars(
            select(RunEvent)
            .where(RunEvent.weighed_at.is_(None))
            .order_by(RunEvent.created_at, RunEvent.position)
            .limit(READ)
        ).all()
        known: dict[UUID, tuple[SandboxRun | None, Document | None]] = {}
        stands: dict[UUID, str | None] = {}
        usual: dict[UUID, tuple[int, int] | None] = {}
        found: list[SupervisorIncident] = []
        for event in events:
            if event.run_id not in known:
                run = session.get(SandboxRun, event.run_id)
                known[event.run_id] = (run, self._document(run) if run is not None else None)
                stands[event.run_id] = session.scalar(
                    select(RunEvent.stage)
                    .where(
                        RunEvent.run_id == event.run_id,
                        RunEvent.weighed_at.is_not(None),
                        RunEvent.stage.is_not(None),
                    )
                    .order_by(RunEvent.created_at.desc())
                    .limit(1)
                )
            run, document = known[event.run_id]
            facts = dict(event.facts or {})
            event.task = stages.task_of(document, event.step or facts.get("at") or facts.get("to"))
            stage = stages.stage_of(event.task) or stages.STAGE_OF_OUTCOME.get(
                str(event.outcome or "")
            )
            before = stands[event.run_id]
            event.stage = stage or (before if event.kind in ("waits", "finished") else None)
            event.weighed_at = now
            if stage is not None:
                stands[event.run_id] = stage
            if not follow or run is None:
                continue
            for moment in self._moments(session, run, event, before, stage, usual):
                found.append(moment)
        self._prune(session, now)
        return found

    def _moments(
        self,
        session: Session,
        run: SandboxRun,
        event: RunEvent,
        before: str | None,
        stage: str | None,
        usual: dict[UUID, tuple[int, int] | None],
    ) -> list[SupervisorIncident]:
        title = _words(run.title, 160)
        said: list[tuple[str, str, str, dict[str, Any]]] = []
        tag = str(event.id)[:8]
        if (
            event.kind in ("began", "progress", "back")
            and stage is not None
            and before is not None
            and stage != before
        ):
            said.append(
                (
                    "stage",
                    f"{run.id}:{tag}:stage",
                    # A run that repairs a red check goes back: said as what it is.
                    f"The run “{title}” went back from stage {before} "
                    f"({stages.STAGES[before]}) to stage {stage} ({stages.STAGES[stage]})."
                    if stage < before
                    else f"The run “{title}” came to the end of stage {before} "
                    f"({stages.STAGES[before]}) and goes on with stage {stage} "
                    f"({stages.STAGES[stage]}).",
                    {"stage": before, "next": stage, "back": stage < before or None},
                )
            )
        # Where the run stands when it waits or ends: the stage its last task belongs to.
        stands = stage or before
        if event.kind == "waits" and stands is not None:
            said.append(
                (
                    "stage",
                    f"{run.id}:{tag}:stage",
                    f"The run “{title}” waits for the administrator in stage {stands} "
                    f"({stages.STAGES[stands]}): {event.detail or event.outcome or ''}",
                    {"stage": stands, "waits": True},
                )
            )
        if event.kind == "finished" and event.state == "succeeded" and stands is not None:
            said.append(
                (
                    "stage",
                    f"{run.id}:{tag}:stage",
                    f"The run “{title}” ended in stage {stands} "
                    f"({stages.STAGES[stands]}): {event.detail or event.outcome or 'done'}",
                    {"stage": stands, "ended": True},
                )
            )
        # The answer the flow goes on by, not the word the step is recorded under: a clone
        # is recorded as "cloned" and answers "ok", which is the expected one.
        answer = str((event.facts or {}).get("went") or event.outcome or "")
        if (
            event.kind == "ended"
            and event.state == "succeeded"
            and stages.unexpected(event.task, answer)
        ):
            wanted = stages.expected(event.task)
            said.append(
                (
                    "answer",
                    f"{run.id}:{tag}:answer",
                    f"The step {event.step} of the run “{title}” answered “{answer}” "
                    f"where “{wanted}” is expected: {event.detail or 'it gave no reason'}",
                    {"expected": wanted},
                )
            )
        if event.kind in ("progress", "waits") and event.outcome in stages.NOT_AS_HOPED:
            said.append(
                (
                    "answer",
                    f"{run.id}:{tag}:answer",
                    f"The run “{title}” stands at “{event.outcome}”: "
                    f"{event.detail or 'no reason was given'}",
                    {},
                )
            )
        used = (event.facts or {}).get("round")
        if event.kind == "began" and isinstance(used, int) and used > 1:
            if run.id not in usual:
                usual[run.id] = self.usual_rounds(session, run)
            most = usual[run.id]
            if most is not None and used > most[0]:
                said.append(
                    (
                        "rounds",
                        f"{run.id}:rounds",
                        f"The run “{title}” began round {used} at its step {event.step}. "
                        f"The last {most[1]} runs of its flow that ended well used at most "
                        f"{most[0]}.",
                        {"round": used, "usual_most": most[0], "runs": most[1]},
                    )
                )
        return [
            SupervisorIncident(
                kind=KIND,
                ref=ref,
                state="open",
                summary=_words(summary),
                facts={
                    "moment": moment,
                    "run": run.title,
                    "run_kind": run.kind,
                    "step": event.step,
                    "position": event.position,
                    "task": event.task,
                    "outcome": event.outcome,
                    **facts,
                },
                project_id=run.project_id,
                run_id=run.id,
                item_id=run.item_id,
            )
            for moment, ref, summary, facts in said
        ]

    def slow(self, session: Session, now: datetime) -> list[SupervisorIncident]:
        """Steps that have run far longer than a step of that name usually does."""
        rows = session.execute(
            select(SandboxRun, SandboxStep)
            .join(SandboxStep, SandboxStep.run_id == SandboxRun.id)
            .where(
                SandboxRun.kind.in_(WORK_KINDS),
                SandboxRun.state == "running",
                SandboxStep.state == "running",
                SandboxStep.started_at < now - SLOW_LEAST,
            )
            .limit(50)
        ).all()
        found = []
        for run, step in rows:
            usual = self.usual_seconds(session, run, step.name)
            took = (now - _aware(step.started_at)).total_seconds()
            if usual is None or took < SLOW_TIMES * usual:
                continue
            found.append(
                SupervisorIncident(
                    kind=KIND,
                    ref=f"{run.id}:{step.position}:slow",
                    state="open",
                    summary=_words(
                        f"The step {step.name} of the run “{_words(run.title, 160)}” has run "
                        f"{int(took // 60)} minutes. A step of that name usually takes "
                        f"{max(1, int(usual // 60))}."
                    ),
                    facts={
                        "moment": "slow",
                        "run": run.title,
                        "run_kind": run.kind,
                        "step": step.name,
                        "position": step.position,
                        "minutes": int(took // 60),
                        "usual_minutes": max(1, int(usual // 60)),
                    },
                    project_id=run.project_id,
                    run_id=run.id,
                    item_id=run.item_id,
                )
            )
        return found

    @staticmethod
    def passed(session: Session, now: datetime) -> None:
        """Moments nobody looked at while they mattered are closed, and say so."""
        for incident in session.scalars(
            select(SupervisorIncident).where(
                SupervisorIncident.kind == KIND,
                SupervisorIncident.state == "open",
                SupervisorIncident.created_at < now - PASSED_AFTER,
            )
        ):
            incident.state, incident.closed_at, incident.diagnosis = "handled", now, PASSED

    def _prune(self, session: Session, now: datetime) -> None:
        if self._pruned is not None and now - self._pruned < timedelta(hours=1):
            return
        self._pruned = now
        session.execute(
            delete(RunEvent)
            .where(RunEvent.created_at < now - EVENTS_KEPT)
            .execution_options(synchronize_session=False)
        )

    # --- a run, in a fixed and short form ------------------------------------------------

    def record(self, run_id: UUID) -> dict[str, Any]:
        """A run so far as the supervisor reads it: its stages with their steps and how
        each ended, where it stands among the platform's own tasks, what it cost, its
        queue, its place in the line of calls, and what was said and done about it."""
        with self.sessions() as session:
            run = session.get(SandboxRun, run_id)
            if run is None:
                raise ProjectNotFound(str(run_id))
            document = self._document(run)
            project = session.get(ProjectRecord, run.project_id) if run.project_id else None
            item = session.get(BacklogItem, run.item_id) if run.item_id else None
            steps = session.scalars(
                select(SandboxStep)
                .where(SandboxStep.run_id == run_id)
                .order_by(SandboxStep.position)
            ).all()
            grouped: list[dict[str, Any]] = []
            tokens = 0
            dollars = 0.0
            rounds = 1
            for step in steps:
                task = stages.task_of(document, step.name)
                stage = stages.stage_of(task)
                used = step.usage if isinstance(step.usage, dict) else {}
                spent = sum(
                    int(used[key]) for key in ("input", "output") if isinstance(used.get(key), int)
                )
                tokens += spent
                if isinstance(used.get("cost"), int | float):
                    dollars += float(used["cost"])
                round_number = (step.input or {}).get("round")
                if isinstance(round_number, int):
                    rounds = max(rounds, round_number)
                row = {
                    "position": step.position,
                    "step": step.name,
                    "task": task,
                    "state": step.state,
                    # The answer the flow went on by; the word the step is recorded under
                    # beside it where the two differ.
                    "answer": (step.input or {}).get("went") or step.outcome,
                    **(
                        {"recorded_as": step.outcome}
                        if (step.input or {}).get("went") not in (None, step.outcome)
                        else {}
                    ),
                    "expected": stages.expected(task),
                    "round": round_number,
                    "minutes": round(
                        (_aware(step.finished_at) - _aware(step.started_at)).total_seconds() / 60,
                        1,
                    )
                    if step.started_at and step.finished_at
                    else None,
                    "tokens": spent or None,
                    "said": _words(step.detail, 240) or None,
                    "notes": (step.input or {}).get("notes") or None,
                }
                if not grouped or (stage is not None and grouped[-1]["stage"] != stage):
                    grouped.append(
                        {
                            "stage": stage,
                            "what": stages.STAGES.get(str(stage)) if stage else "getting ready",
                            "steps": [],
                        }
                    )
                grouped[-1]["steps"].append(
                    {key: value for key, value in row.items() if value is not None}
                )
            happened = [
                {
                    "at": _when(event.created_at),
                    "what": event.kind,
                    "stage": event.stage,
                    "stands": event.outcome,
                    "said": _words(event.detail, 240) or None,
                }
                for event in session.scalars(
                    select(RunEvent)
                    .where(
                        RunEvent.run_id == run_id,
                        RunEvent.kind.in_(AFTER_THE_STEPS),
                    )
                    .order_by(RunEvent.created_at)
                    .limit(60)
                )
            ]
            most = self.usual_rounds(session, run)
            entry = session.execute(
                select(WorkQueueEntry, WorkQueue)
                .join(WorkQueue, WorkQueue.id == WorkQueueEntry.queue_id)
                .where(WorkQueueEntry.run_id == run_id)
                .limit(1)
            ).first()
            said_before = [
                {
                    "at": _when(incident.created_at),
                    "id": str(incident.id),
                    "kind": incident.kind,
                    "state": incident.state,
                    "moment": (incident.facts or {}).get("moment"),
                    "step": (incident.facts or {}).get("step"),
                    "position": (incident.facts or {}).get("position"),
                    "summary": incident.summary,
                    "diagnosis": incident.diagnosis,
                    "confidence": incident.confidence,
                    "turn_run_id": str(incident.turn_run_id) if incident.turn_run_id else None,
                }
                for incident in session.scalars(
                    select(SupervisorIncident)
                    .where(SupervisorIncident.run_id == run_id)
                    .order_by(SupervisorIncident.created_at)
                    .limit(40)
                )
            ]
            turns = [UUID(row["turn_run_id"]) for row in said_before if row["turn_run_id"]]
            recent = session.scalars(
                select(SupervisorAction)
                .where(
                    SupervisorAction.kind != "read",
                    SupervisorAction.project_id == run.project_id,
                    SupervisorAction.created_at >= run.created_at,
                )
                .order_by(SupervisorAction.created_at.desc())
                .limit(200)
            ).all()
            actions = [
                {
                    "id": str(action.id),
                    "at": _when(action.created_at),
                    "tool": action.tool,
                    "what": action.summary,
                    "reason": action.reason,
                    "outcome": action.outcome,
                    "detail": action.detail,
                }
                for action in reversed(recent)
                if str((action.arguments or {}).get("run") or "") == str(run_id)
                or (action.run_id in turns and action.tool == "conclude_incident")
            ]
            notes = [
                {
                    "id": str(note.id),
                    "at": _when(note.created_at),
                    "by": note.by,
                    "for_step": note.step,
                    "about": note.about,
                    "text": note.text,
                    "why": note.why,
                    "told_to": note.used_position,
                    "taken_back": note.taken_back_at is not None,
                }
                for note in session.scalars(
                    select(RunAmendment)
                    .where(RunAmendment.run_id == run_id, RunAmendment.kind == "note")
                    .order_by(RunAmendment.created_at)
                )
            ]
            # What was changed for this run alone, and still holds.
            amendments = [
                {
                    "id": str(made.id),
                    "kind": made.kind,
                    "task": made.step,
                    "text": made.text,
                    "by": made.by,
                    "why": made.why,
                    "began_with_it": made.used_position,
                }
                for made in session.scalars(
                    select(RunAmendment)
                    .where(
                        RunAmendment.run_id == run_id,
                        RunAmendment.kind != "note",
                        RunAmendment.taken_back_at.is_(None),
                    )
                    .order_by(RunAmendment.created_at, RunAmendment.id)
                )
            ]
            found = {
                "run": {
                    "id": str(run.id),
                    "title": run.title,
                    "kind": run.kind,
                    "flow": _flow_key(run) or None,
                    "project": project.name if project else None,
                    "item": item.title if item is not None else None,
                    "state": run.state,
                    "stands": run.outcome,
                    "said": _words(run.detail, 300) or None,
                    "started_at": _when(run.started_at),
                    "minutes": round(
                        (
                            (_aware(run.finished_at) if run.finished_at else datetime.now(UTC))
                            - _aware(run.started_at)
                        ).total_seconds()
                        / 60,
                        1,
                    )
                    if run.started_at
                    else None,
                    # A run that has ended is held by nothing: it has nothing left to begin.
                    "paused": pause_of(run.data) if run.state in ("queued", "running") else None,
                },
                "stages": grouped,
                "after_the_steps": happened,
                "cost": {"tokens": tokens, "dollars": round(dollars, 4)},
                "rounds": {
                    "used": rounds,
                    "usual_most": most[0] if most else None,
                    "read_from_runs": most[1] if most else 0,
                },
                "queue": {
                    "name": entry[1].name,
                    "state": entry[1].state,
                    "entry": entry[0].state,
                    "position": entry[0].position,
                }
                if entry is not None
                else None,
                "notes": notes,
                "amendments": amendments,
                "said_before": said_before,
                "actions": actions,
            }
        found["line"] = calls.of_run(self.sessions, run_id)
        return found
