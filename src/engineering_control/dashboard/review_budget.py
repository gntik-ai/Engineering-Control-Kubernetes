"""Admission and metering for a project's planning, coverage and connection reviews."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import Select, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import review_flows
from engineering_control.dashboard.project_records import ProjectConflict, active_project
from engineering_control.dashboard.workspace_costs import add_project_usage
from engineering_control.db.models import (
    ChoiceReview,
    ChoiceRun,
    ProjectReviewBudget,
    ReviewEvidenceJob,
)
from engineering_control.models import calls, shape
from engineering_control.models.service import ModelError, Models, Question, Reply, with_shape


class ReviewBudgetHeld(ProjectConflict):
    """No provider request was admitted. Where the project's tokens are why, ``required``
    is what the refused question holds and ``room`` what the project has left."""

    def __init__(self, message: str, *, required: int | None = None, room: int = 0) -> None:
        super().__init__(message)
        self.required, self.room = required, room


def about(tokens: int) -> int:
    """A number of tokens as it is said of an estimate: two figures, rounded up."""
    if tokens < 100:
        return max(tokens, 0)
    unit = int("1" + "0" * (len(str(tokens)) - 2))
    return -(-tokens // unit) * unit


def held_projects() -> Select[tuple[UUID]]:
    return select(ProjectReviewBudget.project_id).where(ProjectReviewBudget.required.is_not(None))


def status(db: Session, project_id: UUID) -> dict[str, int | None]:
    row = db.get(ProjectReviewBudget, project_id)
    return {
        "limit": row.token_limit if row else None,
        "used": row.used if row else 0,
        "reserved": row.reserved if row else 0,
        "required": row.required if row else None,
    }


def held(db: Session, project_id: UUID) -> dict[str, int]:
    """Who holds what the project's review tokens count as held: the calls that are
    out or just came back, the evidence review, a question from before tokens were held
    at sending; and what nobody holds. That last part is what calls held whose end
    nobody could tell: a request that went out and was never heard of again keeps what
    it held, on purpose, and nothing gives it back by itself."""
    row = db.get(ProjectReviewBudget, project_id)
    reserved = int(row.reserved) if row else 0
    by_calls = calls.holding(db, project_id)
    by_evidence = 0
    for job in db.scalars(
        select(ReviewEvidenceJob).where(
            ReviewEvidenceJob.project_id == project_id, ReviewEvidenceJob.reserved > 0
        )
    ):
        kept = (job.result or {}).get("project_reserved")
        by_evidence += int(kept if isinstance(kept, int) else job.reserved)
    by_records = int(
        db.scalar(
            select(func.coalesce(func.sum(ChoiceReview.held), 0)).where(
                ChoiceReview.project_id == project_id, ChoiceReview.claimed_at.is_not(None)
            )
        )
        or 0
    ) + int(
        db.scalar(
            select(func.coalesce(func.sum(ChoiceRun.reserved), 0)).where(
                ChoiceRun.project_id == project_id, ChoiceRun.claimed_at.is_not(None)
            )
        )
        or 0
    )
    known = by_calls + by_evidence + by_records
    return {
        "reserved": reserved,
        "by_calls": by_calls,
        "by_evidence": by_evidence,
        "by_records": by_records,
        "by_nobody": max(reserved - known, 0),
    }


def give_back_unheld(
    sessions: sessionmaker[Session], name: str, expected: int
) -> dict[str, int | None]:
    """The administrator's word: what the project's review tokens count as held and no
    call holds goes back. ``expected`` is the number that was shown: where it changed
    meanwhile nothing is done. A project that was on hold for what was short goes on
    where the room is now enough; its runs are resumed by the administrator, as after
    the limit is raised."""
    with sessions.begin() as db:
        project = active_project(db, name, lock=True)
        row = locked_budget(db, project.id)
        if not row:
            raise ProjectConflict("This project has no limit of review tokens.")
        unheld = held(db, project.id)["by_nobody"]
        if unheld <= 0:
            raise ProjectConflict("Nothing is held that no call holds.")
        if unheld != expected:
            raise ProjectConflict("What is held by no call changed. Reload and look again.")
        row.reserved -= unheld
        if row.required is not None and row.token_limit - row.used - row.reserved >= row.required:
            row.required = None
        db.flush()
        return {**status(db, project.id), "given_back": unheld}


def require_available(db: Session, project_id: UUID) -> None:
    from engineering_control.dashboard import review_settings

    reached = review_settings.over(db, project_id)
    if reached:
        raise ReviewBudgetHeld(reached)
    row = db.get(ProjectReviewBudget, project_id)
    if row and row.required is not None:
        raise ReviewBudgetHeld(
            "The project's review tokens are used up. Raise the limit under Reviews, Settings."
        )


def locked_budget(db: Session, project_id: UUID) -> ProjectReviewBudget | None:
    # SQLite ignores SELECT FOR UPDATE. Acquire the same write lock on both databases.
    return db.scalar(
        update(ProjectReviewBudget)
        .where(ProjectReviewBudget.project_id == project_id)
        .values(reserved=ProjectReviewBudget.reserved)
        .returning(ProjectReviewBudget)
    )


def authorize(
    sessions: sessionmaker[Session], name: str, expected: int | None, limit: int
) -> dict[str, int | None]:
    with sessions.begin() as db:
        project = active_project(db, name, lock=True)
        row = locked_budget(db, project.id)
        if expected != (row.token_limit if row else None):
            raise ProjectConflict("The review token limit changed. Reload the project.")
        if not row:
            row = ProjectReviewBudget(project_id=project.id, used=0, reserved=0)
            db.add(row)
        row.token_limit = limit
        required = row.required or 1
        row.required = required if limit - row.used - row.reserved < required else None
        db.flush()
        return status(db, project.id)


def reservation_size(question: Question) -> int:
    # Reserve input conservatively by UTF-8 byte length. Providers can receive the schema
    # both in the text and as a structured-output parameter, plus message framing.
    if question.native_score is not None:
        from engineering_control.models import decisions, openrouter

        provider, model = question.choices[0]
        route = (
            openrouter.routing(question.upstreams, question.allow_fallbacks, decisions=True)
            if provider == "openrouter"
            else {}
        )
        payload = decisions.body(
            provider,
            model,
            question.system,
            question.prompt,
            question.native_score,
            route,
            question.native_rubric,
        )
        return (
            len(json.dumps(payload, ensure_ascii=False).encode("utf-8")) + question.max_tokens + 256
        )
    text = question.system + with_shape(question) + shape.words(question.schema)
    return len(text.encode("utf-8")) + question.max_tokens + 256


def _short(row: ProjectReviewBudget, needed: int) -> ReviewBudgetHeld:
    """Why the question is not admitted, having written on the row what is short: every
    scheduler sees it after a restart, and the limit is raised by that."""
    row.required = row.required or needed
    required = row.required
    room = max(row.token_limit - row.used - row.reserved, 0)
    return ReviewBudgetHeld(
        f"The project's review tokens are used up: {room:,} are left and the next question "
        f"holds {required:,}. Raise the limit by at least {max(required - room, 1):,} tokens "
        "under Reviews, Settings.",
        required=required,
        room=room,
    )


class NotYet(ReviewBudgetHeld):
    """The project has no room for the call beside what its other calls hold, and has
    room for it without them: it waits until they come back, and looks again. Nothing is
    written as short, and the project is not held."""


def taken(
    db: Session, project_id: UUID, needed: int, *, hold: bool = True
) -> ReviewBudgetHeld | None:
    """Hold ``needed`` of the project's review tokens, inside what the caller writes: a
    call does this when it is sent. Why not, where the project has no room; what is
    short is then written on its row, and the caller commits it. With ``hold`` False
    nothing is held: it only says whether the question would be admitted now.

    What the project's calls hold now comes back: those that are out, and those that
    came back and are counted an instant later. A call holds far more than it uses, so
    most of it is not used. Where the call would fit without it, it is not refused but
    told to wait for them (``NotYet``): the project is held only when the call would
    not fit even alone."""
    from engineering_control.dashboard import review_settings

    # The limit in dollars comes first: it holds whatever the tokens say.
    reached = review_settings.over(db, project_id)
    if reached:
        return ReviewBudgetHeld(reached)
    row = locked_budget(db, project_id)
    if not row:
        return None
    if row.required is None and row.token_limit - row.used - row.reserved >= needed:
        if hold:
            row.reserved += needed
        return None
    # Read with the project's row locked: whoever counts what a call used writes both
    # in one, so what is held and what the calls hold are of the same moment.
    coming_back = calls.holding(db, project_id)
    if (
        coming_back > 0
        and row.required is None
        and row.token_limit - row.used - row.reserved + coming_back >= needed
    ):
        return NotYet("It waits for what the project's other calls hold to come back.")
    return _short(row, needed)


def reserve(sessions: sessionmaker[Session], project_id: UUID, needed: int) -> int:
    """Hold ``needed`` now, for a call that is made at once."""
    with sessions.begin() as db:
        refused = taken(db, project_id, needed)
        held = db.get(ProjectReviewBudget, project_id) is not None and refused is None
    # Commit what is short before reporting it.
    if refused is not None:
        raise refused
    return needed if held else 0


def admitted(sessions: sessionmaker[Session], project_id: UUID, needed: int) -> bool:
    """Whether a question that holds ``needed`` when it is sent may join the line now:
    refused where the project has no room for it. Nothing is held: a call that waits
    holds nothing, so the calls that wait do not stop a project at its limit. Returns
    whether the project has a limit of review tokens at all."""
    with sessions.begin() as db:
        refused = taken(db, project_id, needed, hold=False)
        limited = db.get(ProjectReviewBudget, project_id) is not None
    if refused is not None and not isinstance(refused, NotYet):
        raise refused
    return limited


def refusal(sessions: sessionmaker[Session], project_id: UUID, said: str) -> ReviewBudgetHeld:
    """A call was not sent because the project had no room for it: the same refusal as
    when a question is not admitted, with what is short as its row says now."""
    with sessions() as db:
        row = db.get(ProjectReviewBudget, project_id)
        if row is None or row.required is None:
            return ReviewBudgetHeld(said)
        return ReviewBudgetHeld(
            said,
            required=row.required,
            room=max(row.token_limit - row.used - row.reserved, 0),
        )


# How a call ended without the provider having worked on it: what it held goes back.
NOT_ASKED = ("no_key", "no_account", "configuration", "held", "taken")


def settle_review(
    sessions: sessionmaker[Session],
    project_id: UUID,
    key: UUID | None,
    model: str,
    reply: Reply | None,
    label: str,
    workflow: str,
    run_id: UUID | None,
    budgeted: bool,
) -> None:
    """Count what the call used against what it held when it was sent. Without an
    answer: what it held goes back where no inference ran, and stays reserved where
    nobody can say (the request went out and how it ended is not known)."""
    with sessions.begin() as db:
        held = calls.held_by(db, key)
        if reply is not None:
            add_project_usage(
                db, project_id, model, reply, workflow, held, run_id, counted=budgeted
            )
        elif held and label in NOT_ASKED:
            db.execute(
                update(ProjectReviewBudget)
                .where(ProjectReviewBudget.project_id == project_id)
                .values(reserved=ProjectReviewBudget.reserved - held)
            )


async def ask_review(
    sessions: sessionmaker[Session],
    project_id: UUID,
    models: Models,
    question: Question,
    workflow: str,
    *,
    retry: bool = False,
    run_id: UUID | None = None,
    stage: str = "all",
    budgeted: bool = True,
    patient: bool = False,
) -> Reply:
    """Ask one question of a review. It is admitted while the project has room for it,
    waits its turn in the line holding nothing, and holds its share of the project's
    review tokens from when it is sent. ``patient`` says its asker waits for as long as
    its turn takes: one whose claim on the work does not lapse meanwhile."""
    if run_id:
        question = await asyncio.to_thread(
            review_flows.question_for_run, sessions, project_id, run_id, stage, question
        )
    refused = await asyncio.to_thread(not_sent, sessions, project_id, question.choices[0])
    if refused:
        # Nothing was asked: the project's texts stay where its settings allow.
        raise ModelError("configuration", refused)
    needed = reservation_size(question) if budgeted else 0
    key = uuid4() if budgeted else None
    # A project that has a limit is asked once: a second request would be held for again.
    limited = budgeted and await asyncio.to_thread(admitted, sessions, project_id, needed)
    reply, label = None, ""
    try:
        with calls.asking(
            workflow,
            project=project_id,
            run=run_id,
            patient=patient,
            hold=needed,
            hold_key=key,
        ):
            reply = await models.ask(question, retry=retry and not limited)
        return reply
    except ModelError as exc:
        reply, label = exc.metered, exc.label
        if exc.label == "held":
            # Its turn came and the project had no room for it: it was not sent.
            raise await asyncio.to_thread(refusal, sessions, project_id, exc.detail) from None
        raise
    except BaseException:
        label = "interrupted"
        raise
    finally:
        await asyncio.to_thread(
            settle_review,
            sessions,
            project_id,
            key,
            question.choices[0][1],
            reply,
            label,
            workflow,
            run_id,
            budgeted,
        )


def not_sent(
    sessions: sessionmaker[Session], project_id: UUID, named: tuple[str, str]
) -> str | None:
    """Why a review of the project does not ask this model: its maker is not among those
    the project's texts may be sent to."""
    from engineering_control.dashboard import review_settings
    from engineering_control.models.providers import maker

    with sessions() as db:
        if review_settings.permits(db, project_id, *named):
            return None
    return (
        f"This project's texts are not sent to {maker(*named)}. Allow the maker under "
        "Reviews, Settings, or choose another model there."
    )


def judge_for(
    sessions: sessionmaker[Session], project_id: UUID, answered: tuple[str, str]
) -> tuple[str, str] | None:
    """The judge the project's settings name, where it can judge an answer of this
    model: one that can be asked, of a maker the project's texts may be sent to, and of
    another family than the model that answered. None otherwise."""
    from engineering_control.dashboard import review_settings

    with sessions() as db:
        return review_settings.judge_of(db, project_id, answered)


async def ask_judge(
    sessions: sessionmaker[Session],
    project_id: UUID,
    models: Models,
    question: Question,
    answered: Reply,
    workflow: str,
    *,
    run_id: UUID | None = None,
    stage: str = "all",
    budgeted: bool = True,
    patient: bool = False,
) -> Reply | None:
    """Ask the project's judge the question another model just answered, without showing
    it the answer. None where the project names no judge for that model, or the judge
    gave no usable answer: the first answer then stands as it would without a judge.
    What the judge used is counted under the workflow's name with ``_judge``."""
    judge = await asyncio.to_thread(
        judge_for, sessions, project_id, (answered.provider, answered.model)
    )
    if judge is None:
        return None
    if run_id:
        # The same instructions and limits as the first model had; not its model.
        question = await asyncio.to_thread(
            review_flows.question_for_run, sessions, project_id, run_id, stage, question
        )
    try:
        return await ask_review(
            sessions,
            project_id,
            models,
            replace(question, choices=(judge,)),
            workflow + "_judge",
            budgeted=budgeted,
            patient=patient,
        )
    except (ModelError, ReviewBudgetHeld):
        return None


def also_proposed(title: Any, theirs: list[Any]) -> bool:
    """Whether a judge proposed a record like this one: one of its titles shares at
    least half of this title's words."""

    def words(text: Any) -> set[str]:
        return set("".join(c if c.isalnum() else " " for c in str(text or "").lower()).split())

    mine = words(title)
    return bool(mine) and any(2 * len(mine & words(other)) >= len(mine) for other in theirs)


def release_unused(sessions: sessionmaker[Session], project_id: UUID, reserved: int) -> None:
    with sessions.begin() as db:
        db.execute(
            update(ProjectReviewBudget)
            .where(ProjectReviewBudget.project_id == project_id)
            .values(reserved=ProjectReviewBudget.reserved - reserved)
        )
