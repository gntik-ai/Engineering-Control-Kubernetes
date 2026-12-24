"""A ticket for every call to a model.

Every call goes through one of two doors: a question put to an API account, or the
account an agent's step takes in a sandbox (a question to a subscription is such a step).
At each door a ticket is written: who asked, whom, when it joined, when it was sent and
when it came back. The tickets are the ground of the line the calls will wait in. Until
that is built nothing is held back by them, and a ticket that cannot be written never
stops the call it is for.

Who asks is said by whoever asks, around the call: ``with calls.asking(...)``. It is kept
for the task that asks and for what that task starts, so the door need not be told.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Collection, Iterator
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final, NamedTuple
from uuid import UUID

import structlog
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.db.models import (
    ModelCall,
    ModelCallMark,
    ModelLine,
    ProjectReviewBudget,
    ProviderAccount,
    SandboxRun,
    SandboxStep,
)
from engineering_control.models.subscriptions import SUBSCRIPTIONS

LOG = structlog.get_logger(__name__)

QUESTION: Final = "question"
STEP: Final = "step"
OPEN: Final = ("waiting", "out")
# A call that waits asks for its turn at every pass of the launcher. One that has not
# asked for this long holds no place in the line: what asked for it is gone.
ASKS_WITHIN: Final = timedelta(minutes=2)
# How often the time it last asked is written.
SEEN_EVERY: Final = timedelta(seconds=20)
# Whose turn comes first, the higher class first: what the administrator asks for at
# this moment and waits for; work on items; runs the administrator started; what runs by
# itself. A lower class is served when no higher one waits, and one call in every
# ``LOWEST_EVERY`` goes to the lowest class that waits, so that nothing waits for ever.
CLASSES: Final = ("now", "work", "run", "auto")
CLASS_SAYS: Final = {
    "now": "You are waiting for it",
    "work": "Work on items",
    "run": "A run you started",
    "auto": "Runs by itself",
}
LOWEST_EVERY: Final = 10
# The runs the administrator waits for as they talk, and the reviews that start themselves.
_NOW_KINDS: Final = ("supervisor_turn", "account_check")
_NOW_WORKFLOWS: Final = ("supervisor", "supervisor_advice")
_AUTO_KINDS: Final = ("evaluation", "summaries")
# Runs the administrator started that deliver no item: a review's question, and a
# written case the supervisor's definition is tried on.
_RUN_KINDS: Final = ("question", "supervisor_case")
# What the administrator can say of a run's place in the line.
MARKS: Final = ("front", "held")
# How long tickets are kept, and how many the page reads at most.
KEPT: Final = timedelta(days=30)
READ: Final = 5000
# How many questions an account with an API key takes at once, unless its own number
# says otherwise: an API takes calls side by side, and a narrow lane would only slow it.
API_WIDTH: Final = 4
WIDEST: Final = 64
# How often a question that waits looks whether it is its turn, and how long at most it
# sleeps while its lane is closed.
POLL_SECONDS: Final = 1.0
# A question that waits is looked after every few seconds by who asked it. Not looked
# after for this long, nobody is behind it any more.
GONE_AFTER: Final = timedelta(minutes=10)
CLOSED_POLL_SECONDS: Final = 5.0
# How long a call waits before it looks again where the line could not be read.
UNREAD_POLL_SECONDS: Final = 5.0
_TURN: Final = threading.Lock()


class Turn(NamedTuple):
    """Whether a call is sent now; otherwise in how many seconds to look again, or why
    it is not sent at all: ``gone`` (its account takes no question any more), ``held``
    (its project has no review tokens for it; ``said`` is why), ``taken`` (its run left
    the line), ``unwritten`` (it has no ticket: no call goes to a model without one)."""

    sent: bool
    again: float = 0.0
    why: str = ""
    said: str = ""


# How long a call that waits sleeps while the line is being emptied.
DRAIN_POLL_SECONDS: Final = 5.0
# Counted up whenever a call of this process comes back or a lane changes: a question
# that waits looks again at once, instead of when it would have looked next.
_MOVES: list[int] = [0]


def moves() -> int:
    return _MOVES[0]


def _moved() -> None:
    _MOVES[0] += 1


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def width_of(account: ProviderAccount) -> int:
    """How many questions the account takes at once: its lane's width."""
    try:
        wanted = int(account.questions_at_once or API_WIDTH)
    except (TypeError, ValueError):
        wanted = API_WIDTH
    return max(1, min(wanted, WIDEST))


def lanes_of(account: ProviderAccount) -> dict[str, int]:
    """The models of the account that have a lane of their own, by their name in small
    letters, each with how many calls it takes at once."""
    found: dict[str, int] = {}
    kept = account.model_lanes if isinstance(account.model_lanes, dict) else {}
    for name, wide in kept.items():
        try:
            found[str(name).strip().lower()] = max(1, min(int(wide), WIDEST))
        except (TypeError, ValueError):
            continue
    return found


def clean_lanes(value: Any) -> dict[str, int] | None:
    """The lanes of single models as they are kept: a name, and a number from 1 on."""
    if value in (None, "", {}):
        return None
    if not isinstance(value, dict) or len(value) > 40:
        raise ValueError("The lanes of models are given as model: how many at once")
    cleaned: dict[str, int] = {}
    for name, wide in value.items():
        model = " ".join(str(name).split())
        if not model or len(model) > 200:
            raise ValueError("A lane names its model")
        try:
            number = int(wide)
        except (TypeError, ValueError) as error:
            raise ValueError(f"How many calls {model} takes at once is a number") from error
        if not 1 <= number <= WIDEST:
            raise ValueError(f"A model takes between 1 and {WIDEST} calls at once")
        cleaned[model] = number
    return cleaned or None


def closed_until(account: ProviderAccount, now: datetime | None = None) -> datetime | None:
    """Until when the account's lane is closed: its provider said it is busy, or its
    subscription said until when it is limited. None while it is open."""
    until = account.limited_until
    if account.state != "limited" or until is None:
        return None
    until = _aware(until)
    return until if until > (now or datetime.now(UTC)) else None


def model_key(model: str | None) -> str:
    """How a model is named among an account's closed models: "" for the client's own."""
    return (model or "").strip().lower()


def open_models(account: ProviderAccount, now: datetime) -> dict[str, str]:
    """The account's closed models whose time has not passed yet."""
    kept: dict[str, str] = {}
    for name, until in (account.closed_models or {}).items():
        try:
            when = _aware(datetime.fromisoformat(str(until)))
        except ValueError:
            continue
        if when > now:
            kept[str(name)] = when.isoformat()
    return kept


def model_closed_until(
    account: ProviderAccount, model: str | None, now: datetime | None = None
) -> datetime | None:
    """Until when the provider refuses that model on the account, while it takes its
    other models; None while it takes the model."""
    until = open_models(account, now or datetime.now(UTC)).get(model_key(model))
    return datetime.fromisoformat(until) if until is not None else None


def out_by_model(
    db: Session, account: ProviderAccount, now: datetime
) -> tuple[int, dict[str, int]]:
    """What is out to the account now: how many questions, and how many calls of each
    model, questions and steps alike. A question whose asker is gone no longer counts
    once the time it held its place for has passed, and a step's ticket counts for as
    long as its step is there."""
    questions = 0
    models: dict[str, int] = {}
    for ticket, step_state in db.execute(
        select(ModelCall, SandboxStep.state)
        .outerjoin(SandboxStep, SandboxStep.id == ModelCall.step_id)
        .where(ModelCall.account_id == account.id, ModelCall.state == "out")
    ):
        if ticket.door == QUESTION:
            if ticket.held_until is not None and _aware(ticket.held_until) <= now:
                continue
            questions += 1
        elif step_state not in ("pending", "running"):
            continue
        name = (ticket.model or "").strip().lower()
        models[name] = models.get(name, 0) + 1
    return questions, models


@dataclass(frozen=True)
class Who:
    """Who asks: the review or kind of run, its project and run, and what for.
    ``patient`` says the asker waits in the line for as long as its turn takes: a run
    that keeps no claim that would lapse meanwhile."""

    workflow: str
    project: UUID | None = None
    run: UUID | None = None
    about: str = ""
    patient: bool = False
    # The class of its turn, where the asker knows it: a run that started itself says so.
    klass: str = ""
    # What the call holds of its project's review tokens from when it is sent, and what
    # its asker finds the hold by afterwards. A call that waits holds nothing.
    hold: int = 0
    hold_key: UUID | None = None

    def as_data(self) -> dict[str, str]:
        return {
            key: str(value) for key, value in asdict(self).items() if value and key != "patient"
        }

    @staticmethod
    def of(data: Any) -> Who | None:
        if not isinstance(data, dict) or not data.get("workflow"):
            return None

        def key(name: str) -> UUID | None:
            try:
                return UUID(str(data[name])) if data.get(name) else None
            except ValueError:
                return None

        klass = str(data.get("klass") or "")
        try:
            hold = max(0, int(data.get("hold") or 0))
        except (TypeError, ValueError):
            hold = 0
        return Who(
            str(data["workflow"])[:64],
            key("project"),
            key("run"),
            str(data.get("about") or ""),
            klass=klass if klass in CLASSES else "",
            hold=hold,
            hold_key=key("hold_key"),
        )


def class_of(workflow: str, kind: str = "", said: str = "") -> str:
    """The class of a call's turn: what the asker said, or else what it is by the kind
    of run it is a step of and the name of the review that asks."""
    if said in CLASSES:
        return said
    if kind in _NOW_KINDS or workflow in _NOW_WORKFLOWS:
        return "now"
    if kind in _AUTO_KINDS or workflow.startswith("automatic_"):
        return "auto"
    if kind and kind not in _RUN_KINDS:
        return "work"
    return "run"


_WHO: ContextVar[Who | None] = ContextVar("who_asks_a_model", default=None)


def who() -> Who | None:
    return _WHO.get()


# --- how long who waits ------------------------------------------------------------------
#
# The line is the one place that says how long a call waits: no asker keeps a number of
# its own. A run says it is patient and waits for as long as its turn takes. What cannot
# (a page of the console, where nobody waits that long; a review that keeps a claim of
# its own that would lapse) stays in the line this long and is then told to ask later.
IMPATIENT_SECONDS: Final = 60.0
# The same for a question to a subscription, which needs a sandbox to be asked in.
IMPATIENT_STEP_SECONDS: Final = 600.0
# The longest a lane stays closed on one word of its provider, for an asker that waits.
CLOSED_LONGEST: Final = 900.0
# How long an asker that was told "not now, later" leaves it before it asks again.
AGAIN_SECONDS: Final = 60.0


def patience(door: str) -> float | None:
    """How long whoever asks now stays in the line of that door before it is told to
    ask again later. None: for as long as its turn takes."""
    asker = _WHO.get()
    if asker is not None and asker.patient:
        return None
    return IMPATIENT_STEP_SECONDS if door == STEP else IMPATIENT_SECONDS


@contextlib.contextmanager
def asking(
    workflow: str,
    *,
    project: UUID | None = None,
    run: UUID | None = None,
    about: str = "",
    patient: bool = False,
    klass: str = "",
    hold: int = 0,
    hold_key: UUID | None = None,
) -> Iterator[None]:
    """What is asked inside is asked by this. An asker that is named already, further
    out, keeps its name: it knows better what the call is for. What the call holds is
    said by who counts it, further in, and is added to the name."""
    named = _WHO.get()
    if named is not None:
        if not hold or named.hold:
            yield
            return
        token = _WHO.set(
            replace(named, hold=hold, hold_key=hold_key, project=named.project or project)
        )
        try:
            yield
        finally:
            _WHO.reset(token)
        return
    token = _WHO.set(
        Who(workflow[:64], project, run, about[:300], patient, klass, max(0, hold), hold_key)
    )
    try:
        yield
    finally:
        _WHO.reset(token)


def _safe(done: Any) -> Any:
    """A ticket is a record, not a condition: what goes wrong with it is logged."""
    try:
        return done()
    except Exception as error:  # noqa: BLE001 - never the call's failure
        LOG.warning("model_call_ticket_failed", error=str(error)[:300])
        return None


def sent(
    sessions: sessionmaker[Session], *, provider: str, model: str, account: UUID | None
) -> UUID | None:
    """A question goes out to an API account now: its ticket, joined and sent at once."""

    def write() -> UUID:
        asked = _WHO.get() or Who("")
        now = datetime.now(UTC)
        with sessions.begin() as db:
            ticket = ModelCall(
                door=QUESTION,
                provider=provider[:32],
                model=model[:200],
                account_id=account,
                state="out",
                klass=class_of(asked.workflow, said=asked.klass),
                workflow=asked.workflow,
                project_id=asked.project,
                run_id=asked.run,
                about=asked.about,
                joined_at=now,
                sent_at=now,
            )
            db.add(ticket)
            db.flush()
            return ticket.id

    found: UUID | None = _safe(write)
    return found


def ended(
    sessions: sessionmaker[Session], ticket: UUID | None, *, outcome: str = "", tokens: int | None
) -> None:
    if ticket is None:
        return

    def write() -> None:
        with sessions.begin() as db:
            row = db.get(ModelCall, ticket)
            if row is not None and row.state in OPEN:
                row.state = "failed" if outcome else "done"
                row.outcome, row.tokens, row.ended_at = outcome[:40], tokens, datetime.now(UTC)
                if outcome in NEVER_ASKED:
                    _give_back(db, row)

    _safe(write)
    _moved()


# How a call ended that was certainly never worked on: what it held is given back at
# once. A provider that was busy is not among them: it may have been one that did not
# answer in time, and whoever asked says what becomes of what such a call held.
NEVER_ASKED: Final = ("refused", "no_room", "held", "taken")
# A hold nobody counted this long after its call ended: its asker is gone.
HOLD_KEPT: Final = timedelta(minutes=15)


def _give_back(db: Session, ticket: ModelCall) -> None:
    """What the call holds goes back to its project's review tokens."""
    if ticket.held and ticket.project_id is not None:
        db.execute(
            update(ProjectReviewBudget)
            .where(ProjectReviewBudget.project_id == ticket.project_id)
            .values(reserved=ProjectReviewBudget.reserved - int(ticket.held))
        )
    ticket.held = 0


# What ``_take`` says where the call is neither sent nor refused: it looks again.
NOT_YET: Final = "\x00not yet"
# What came back is counted within an instant: it looks again soon.
SETTLING_POLL_SECONDS: Final = 0.05


def _take(db: Session, ticket: ModelCall) -> str | None:
    """The call is about to be sent: it takes what it holds of its project's review
    tokens now, not while it waited. Why it may not, where the project has no room for
    it: it is then not sent."""
    if not ticket.hold or ticket.held or ticket.project_id is None:
        return None
    # The admission of reviews is the dashboard's; this module is below it.
    from engineering_control.dashboard import review_budget

    # A call that does not fit beside what the project's other calls hold, and would
    # without it, is not refused: it waits for them (see ``review_budget.taken``).
    refused = review_budget.taken(db, ticket.project_id, int(ticket.hold))
    if refused is None:
        ticket.held = int(ticket.hold)
        return None
    if isinstance(refused, review_budget.NotYet):
        return NOT_YET
    return str(refused)


def holding(db: Session, project: UUID) -> int:
    """What the project's calls hold of its review tokens now: the calls that are out,
    and those that came back and are not counted yet."""
    return int(
        db.scalar(
            select(func.coalesce(func.sum(ModelCall.held), 0)).where(
                ModelCall.project_id == project, ModelCall.held > 0
            )
        )
        or 0
    )


def held_by(db: Session, key: UUID | None) -> int:
    """What the calls of one asking hold now, taken off their tickets: their asker
    counts it as used, or gives it back, in the same transaction."""
    if key is None:
        return 0
    total = 0
    for ticket in db.scalars(
        select(ModelCall).where(ModelCall.hold_key == key, ModelCall.held > 0)
    ):
        total += int(ticket.held or 0)
        ticket.held = 0
    return total


def sent_since(db: Session, key: UUID | None, since: datetime | None) -> bool:
    """Whether a call of that asking went out since then and was not sent back: one
    that only waited used nothing, and is simply asked again."""
    if key is None:
        return True
    query = (
        select(func.count())
        .select_from(ModelCall)
        .where(ModelCall.hold_key == key, ModelCall.sent_at.is_not(None))
    )
    if since is not None:
        query = query.where(ModelCall.joined_at >= since - timedelta(minutes=1))
    return (db.scalar(query) or 0) > 0


def unasked(db: Session, key: UUID | None) -> None:
    """The asking is given up before it was sent: its tickets leave the line."""
    if key is None:
        return
    now = datetime.now(UTC)
    for ticket in db.scalars(
        select(ModelCall).where(ModelCall.hold_key == key, ModelCall.state == "waiting")
    ):
        ticket.state, ticket.outcome, ticket.ended_at = "failed", "taken", now
        _give_back(db, ticket)
        step = db.get(SandboxStep, ticket.step_id) if ticket.step_id is not None else None
        asked = db.get(SandboxRun, step.run_id) if step is not None else None
        if asked is not None and asked.kind == "question" and asked.finished_at is None:
            asked.cancel_requested = True


def draining(db: Session) -> bool:
    """Whether the line is being emptied: nothing new is sent then."""
    row = db.get(ModelLine, 1)
    return bool(row is not None and row.draining)


def drain(sessions: sessionmaker[Session], on: bool) -> dict[str, Any]:
    """Empty the line, or let it go again. While it is emptied nothing new is sent and
    what is out comes back; what waits keeps its place."""
    with sessions.begin() as db:
        row = db.get(ModelLine, 1)
        if row is None:
            row = ModelLine(id=1, draining=False)
            db.add(row)
        if bool(row.draining) != on:
            row.draining, row.since = on, datetime.now(UTC)
    _moved()
    return {"draining": on}


def take_away(db: Session, run: UUID, why: str = "taken") -> int:
    """A run that stopped leaves the line: what it has waiting is taken away, and is
    asked again when the run is resumed. What it has out still comes back. How many."""
    now = datetime.now(UTC)
    taken = 0
    for ticket in db.scalars(
        select(ModelCall).where(ModelCall.run_id == run, ModelCall.state == "waiting")
    ):
        ticket.state, ticket.outcome, ticket.ended_at = "failed", why[:40], now
        _give_back(db, ticket)
        taken += 1
        step = db.get(SandboxStep, ticket.step_id) if ticket.step_id is not None else None
        asked = db.get(SandboxRun, step.run_id) if step is not None else None
        if asked is not None and asked.kind == "question" and asked.finished_at is None:
            # A question to a subscription waits as a run of its own: it is stopped
            # before a sandbox is started for it.
            asked.cancel_requested = True
    if taken:
        _moved()
    return taken


# --- how long ------------------------------------------------------------------------------

# What a lane's calls are measured over, and how many of the last of them.
MEASURED_OVER: Final = timedelta(hours=24)
MEASURED_CALLS: Final = 200


def _naive(value: datetime) -> datetime:
    return value.replace(tzinfo=None)


def _typical(db: Session, accounts: list[UUID], now: datetime) -> float | None:
    """How long a call to these accounts takes: the middle one of their last calls that
    were answered, within a day. None where none was."""
    if not accounts:
        return None
    took = sorted(
        (_naive(ended) - _naive(sent)).total_seconds()
        for sent, ended in db.execute(
            select(ModelCall.sent_at, ModelCall.ended_at)
            .where(
                ModelCall.account_id.in_(accounts),
                ModelCall.state == "done",
                ModelCall.sent_at.is_not(None),
                ModelCall.ended_at >= now - MEASURED_OVER,
            )
            .order_by(ModelCall.ended_at.desc())
            .limit(MEASURED_CALLS)
        )
        if sent is not None and ended is not None
    )
    return took[len(took) // 2] if took else None


# A step of one name is measured over a month: there are few of them in a day.
STEP_MEASURED_OVER: Final = timedelta(days=30)
STEP_MEASURED_CALLS: Final = 50


def _typical_of_step(db: Session, name: str, now: datetime) -> float | None:
    """How long a step of this name takes an agent: the middle one of the last that were
    answered, within a month. None where none was. An agent that writes a fix is out
    for half an hour where a question to the same account is answered in a minute, so
    the one is not measured by the other."""
    took = sorted(
        (_naive(ended) - _naive(sent)).total_seconds()
        for sent, ended in db.execute(
            select(ModelCall.sent_at, ModelCall.ended_at)
            .join(SandboxStep, SandboxStep.id == ModelCall.step_id)
            .where(
                SandboxStep.name == name,
                ModelCall.state == "done",
                ModelCall.sent_at.is_not(None),
                ModelCall.ended_at >= now - STEP_MEASURED_OVER,
            )
            .order_by(ModelCall.ended_at.desc())
            .limit(STEP_MEASURED_CALLS)
        )
        if sent is not None and ended is not None
    )
    return took[len(took) // 2] if took else None


def about_wait(
    in_front: int, out: int, wide: int, typical: float | None, closed: float = 0.0
) -> float | None:
    """About how many seconds until a call is sent that has ``in_front`` calls waiting
    before it, in a lane ``wide`` that has ``out`` out, where a call takes ``typical``.

    It goes when as many came back as there are calls before it beyond the places that
    are free. A lane gives back ``wide`` places in the time one call takes, and what is
    out now is taken to be half done. ``closed`` is for how long the lane sends nothing.
    None where it has to wait and nobody knows how long a call takes there."""
    wide = max(1, wide)
    needed = in_front - max(wide - out, 0) + 1
    if needed <= 0:
        return closed
    if typical is None:
        return None
    rounds = -(-needed // wide)
    return closed + (rounds - 1) * typical + typical / 2


def ahead(db: Session, run: UUID, now: datetime | None = None) -> dict[str, Any] | None:
    """Where a run stands in the line: how many of its calls wait, how many calls of
    others go before the first of them, and about how long that is. None where it has
    nothing waiting."""
    now = now or datetime.now(UTC)
    mine = db.scalars(
        select(ModelCall)
        .where(ModelCall.run_id == run, ModelCall.state == "waiting")
        .order_by(ModelCall.joined_at)
    ).all()
    if not mine:
        return None
    emptied = draining(db)
    best: tuple[int, float | None] | None = None
    seen: set[tuple[str, str]] = set()
    for ticket in mine:
        # One reading for each lane the run waits in: a question waits for its account,
        # a step for any account of its provider.
        lane = (ticket.door, str(ticket.account_id or ticket.provider))
        if lane in seen:
            continue
        seen.add(lane)
        if ticket.door == QUESTION and ticket.account_id is not None:
            account = db.get(ProviderAccount, ticket.account_id)
            accounts = [account] if account is not None else []
            line = list(
                db.scalars(
                    select(ModelCall).where(
                        ModelCall.door == QUESTION,
                        ModelCall.state == "waiting",
                        ModelCall.account_id == ticket.account_id,
                    )
                )
            )
            wide = width_of(account) if account is not None else 1
            out = out_by_model(db, account, now)[0] if account is not None else 0
        else:
            accounts = [
                account
                for account in db.scalars(
                    select(ProviderAccount).where(
                        ProviderAccount.provider == ticket.provider,
                        ProviderAccount.archived_at.is_(None),
                        ProviderAccount.paused.is_(False),
                    )
                )
                if account.state in ("ready", "unchecked", "limited")
            ]
            line = list(
                db.scalars(
                    select(ModelCall).where(
                        ModelCall.door == STEP,
                        ModelCall.state == "waiting",
                        ModelCall.provider == ticket.provider,
                    )
                )
            )
            wide = sum(account.max_concurrent for account in accounts)
            out = (
                db.scalar(
                    select(func.count())
                    .select_from(ModelCall)
                    .join(SandboxStep, SandboxStep.id == ModelCall.step_id)
                    .where(
                        ModelCall.door == STEP,
                        ModelCall.state == "out",
                        ModelCall.account_id.in_([account.id for account in accounts]),
                        SandboxStep.state.in_(("pending", "running")),
                    )
                )
                or 0
            )
        if not accounts:
            continue
        ordered = _ordered(db, line, accounts[0])
        place = next(
            (index for index, waiting in enumerate(ordered) if waiting.run_id == run), None
        )
        if place is None:
            # Held by the administrator: it has no turn until it is let go.
            return {"waiting": len(mine), "in_front": None, "about_seconds": None, "why": "held"}
        closed = max(
            (
                (until - now).total_seconds()
                for until in (closed_until(account, now) for account in accounts)
                if until is not None
            ),
            default=0.0,
        )
        if len(accounts) > 1 and any(closed_until(a, now) is None for a in accounts):
            closed = 0.0
        about = about_wait(
            place, out, wide, _typical(db, [account.id for account in accounts], now), closed
        )
        if best is None or (about is not None and (best[1] is None or about < best[1])):
            best = (place, about)
    if best is None:
        return {"waiting": len(mine), "in_front": None, "about_seconds": None, "why": "account"}
    return {
        "waiting": len(mine),
        "in_front": best[0],
        # While the line is being emptied nothing is sent: nobody can say how long.
        "about_seconds": None if emptied or best[1] is None else round(best[1], 1),
        "why": "emptied" if emptied else "",
    }


def pace(db: Session, run: UUID, now: datetime | None = None, last: int = 40) -> dict[str, Any]:
    """How fast a run's calls come back: over the last of them, how many per second of
    the time it had a call in the line or out. Time it stood still does not count."""
    now = now or datetime.now(UTC)
    ended = db.execute(
        select(ModelCall.joined_at, ModelCall.ended_at)
        .where(
            ModelCall.run_id == run,
            ModelCall.state == "done",
            ModelCall.sent_at.is_not(None),
            ModelCall.ended_at.is_not(None),
        )
        .order_by(ModelCall.ended_at.desc())
        .limit(last)
    ).all()
    total = (
        db.scalar(
            select(func.count())
            .select_from(ModelCall)
            .where(ModelCall.run_id == run, ModelCall.state == "done")
        )
        or 0
    )
    if len(ended) < 3:
        return {"calls": int(total), "per_second": None}
    spans = sorted((_naive(joined), _naive(end)) for joined, end in ended)
    # What is out or waits now belongs to the same stretch of work.
    spans.append((spans[-1][1], _naive(now)))
    busy, (start, stop) = 0.0, spans[0]
    for began, finished in spans[1:]:
        if began > stop + timedelta(minutes=2):
            busy += (stop - start).total_seconds()
            start, stop = began, finished
        else:
            stop = max(stop, finished)
    busy += (stop - start).total_seconds()
    return {"calls": int(total), "per_second": len(ended) / busy if busy > 0 else None}


def tidy(db: Session, now: datetime | None = None) -> None:
    """Close what nobody is behind any more, and give back what it held."""
    now = now or datetime.now(UTC)
    # A step that ended without its ticket being closed: the page says what is out, not
    # what once was.
    for ticket, step in db.execute(
        select(ModelCall, SandboxStep)
        .outerjoin(SandboxStep, SandboxStep.id == ModelCall.step_id)
        .where(ModelCall.door == STEP, ModelCall.state.in_(OPEN))
    ).all():
        if step is None or step.state not in ("pending", "running"):
            ticket.state, ticket.ended_at = "lost", now
            ticket.outcome = "gone" if step is None else str(step.outcome or step.state)[:40]
    # A question that never reported back: the process that asked is gone.
    for ticket in db.scalars(
        select(ModelCall).where(
            ModelCall.door == QUESTION,
            ModelCall.state == "out",
            (ModelCall.sent_at < now - timedelta(hours=2))
            | (ModelCall.held_until < now - HOLD_KEPT),
        )
    ):
        ticket.state, ticket.ended_at, ticket.outcome = "lost", now, "never came back"
    # A question that waits and that nobody looked after for a while: the process
    # that asked is gone, and it has no turn to take.
    for ticket in db.scalars(
        select(ModelCall).where(
            ModelCall.door == QUESTION,
            ModelCall.state == "waiting",
            func.coalesce(ModelCall.seen_at, ModelCall.joined_at) < now - GONE_AFTER,
        )
    ):
        ticket.state, ticket.ended_at, ticket.outcome = "lost", now, "nobody waited for it"
    # What a call held that nobody counted: whoever asked is gone, and it goes back.
    for ticket in db.scalars(
        select(ModelCall).where(
            ModelCall.held > 0,
            ModelCall.state.not_in(OPEN),
            ModelCall.ended_at < now - HOLD_KEPT,
        )
    ):
        _give_back(db, ticket)


def quietly(db: Session, write: Any, *given: Any) -> bool:
    """Write a ticket inside what else the session does, so that a ticket that cannot
    be written takes nothing else with it. Whether it was written: a step whose ticket
    is not is given no account, since no call goes to a model without one."""
    try:
        with db.begin_nested():
            write(db, *given)
    except Exception as error:  # noqa: BLE001 - never the step's failure
        LOG.warning("model_call_ticket_failed", error=str(error)[:300])
        return False
    return True


def step_waits(db: Session, step: SandboxStep, run: Any, model: str) -> ModelCall:
    """The ticket of a step that wants an account, made the first time it asks for one."""
    ticket = db.scalar(
        select(ModelCall).where(ModelCall.step_id == step.id, ModelCall.state.in_(OPEN))
    )
    if ticket is None:
        data = run.data if run is not None and isinstance(run.data, dict) else {}
        named = Who.of(data.get("who")) or Who("")
        flow = data.get("flow")
        key = flow.get("key") if isinstance(flow, dict) else None
        title = run.title if run is not None else ""
        ticket = ModelCall(
            door=STEP,
            provider=str(step.provider or "").split(",")[0][:32],
            model=model[:200],
            state="waiting",
            klass=class_of(
                named.workflow, str(run.kind) if run is not None else "", said=named.klass
            ),
            workflow=named.workflow or str(key or (run.kind if run is not None else ""))[:64],
            project_id=named.project or getattr(run, "project_id", None),
            run_id=named.run or step.run_id,
            step_id=step.id,
            about=(named.about or f"{title}: {step.name}")[:300],
            joined_at=datetime.now(UTC),
            # A step that is tried again because its account refused it does not go
            # to the back of the line.
            returned_at=datetime.now(UTC)
            if int((step.input or {}).get("account_retries") or 0) > 0
            else None,
            hold=named.hold or None,
            hold_key=named.hold_key,
        )
        db.add(ticket)
    elif ticket.state == "waiting" and (ticket.model or "") != model[:200]:
        # What the step asks for is known better now (the model its flow starts it
        # with): the line weighs that model, and not the one it joined with.
        ticket.model = model[:200]
    now = datetime.now(UTC)
    seen = ticket.seen_at
    if seen is None or seen.replace(tzinfo=UTC) < now - SEEN_EVERY:
        ticket.seen_at = now
    return ticket


def given(db: Session, step: SandboxStep) -> dict[UUID, int]:
    """By account, the calls it was given a moment ago whose sandbox has not started
    yet: they have the account already, though no step of theirs runs. Without this an
    account would be given twice in one pass. The asking step's own is not counted."""
    since = datetime.now(UTC) - ASKS_WITHIN
    found: dict[UUID, int] = {}
    for account, count in db.execute(
        select(ModelCall.account_id, func.count())
        .join(SandboxStep, SandboxStep.id == ModelCall.step_id)
        .where(
            ModelCall.door == STEP,
            ModelCall.state == "out",
            ModelCall.sent_at >= since,
            ModelCall.account_id.is_not(None),
            ModelCall.step_id != step.id,
            SandboxStep.state == "pending",
        )
        .group_by(ModelCall.account_id)
    ):
        if account is not None:
            found[account] = int(count)
    return found


def _ordered(db: Session, line: list[ModelCall], account: ProviderAccount) -> list[ModelCall]:
    """The calls that wait for an account, in the order they are sent.

    A call the provider sent back as busy goes before the ones that were never sent.
    Then the calls of a run the administrator put in front. Then the highest class that
    waits, but one call in every ``LOWEST_EVERY`` the lowest; within a class, the runs
    in turn, the one the account served longest ago first; of one run, the call that
    joined first. The calls of a run that is held are not in it: they have no turn."""
    runs = {ticket.run_id for ticket in line if ticket.run_id is not None}
    marks: dict[UUID | None, str] = {}
    if runs:
        for key, said in db.execute(
            select(ModelCallMark.run_id, ModelCallMark.mark).where(ModelCallMark.run_id.in_(runs))
        ):
            marks[key] = said
    line = [ticket for ticket in line if marks.get(ticket.run_id) != "held"]
    if not line:
        return []
    # The runs in turn: the one this account served longest ago goes first, and one it
    # never served before all. A call of no run is a run of its own.
    served: dict[UUID | None, datetime] = {}
    if runs:
        for key, last in db.execute(
            select(ModelCall.run_id, func.max(ModelCall.sent_at))
            .where(
                ModelCall.account_id == account.id,
                ModelCall.run_id.in_(runs),
                ModelCall.sent_at.is_not(None),
            )
            .group_by(ModelCall.run_id)
        ):
            if last is not None:
                served[key] = last

    def place(ticket: ModelCall) -> tuple[bool, str, str, str]:
        last = served.get(ticket.run_id) if ticket.run_id is not None else None
        return (
            last is not None,
            last.replace(tzinfo=None).isoformat() if last is not None else "",
            ticket.joined_at.replace(tzinfo=None).isoformat(),
            str(ticket.id),
        )

    def rank(ticket: ModelCall) -> int:
        return CLASSES.index(ticket.klass) if ticket.klass in CLASSES else CLASSES.index("run")

    back = sorted(
        (ticket for ticket in line if ticket.returned_at is not None),
        key=lambda ticket: (ticket.returned_at.replace(tzinfo=None).isoformat(), str(ticket.id)),  # type: ignore[union-attr]
    )
    never = [ticket for ticket in line if ticket.returned_at is None]
    front = sorted((t for t in never if marks.get(t.run_id) == "front"), key=place)
    others = [ticket for ticket in never if marks.get(ticket.run_id) != "front"]
    waiting = sorted({rank(ticket) for ticket in others})
    if len(waiting) > 1:
        sent = db.scalar(
            select(func.count())
            .select_from(ModelCall)
            .where(ModelCall.account_id == account.id, ModelCall.sent_at.is_not(None))
        )
        if (sent or 0) % LOWEST_EVERY == LOWEST_EVERY - 1:
            waiting = [waiting[-1], *waiting[:-1]]
    by_class = [
        ticket
        for turn in waiting
        for ticket in sorted((t for t in others if rank(t) == turn), key=place)
    ]
    return [*back, *front, *by_class]


def first_in_line(
    db: Session,
    step: SandboxStep,
    account: ProviderAccount,
    accepts: Any,
    aside: Collection[UUID] = (),
) -> bool:
    """Whether an account that has room goes to this step's call: whether it is the
    call whose turn it is (see ``_ordered``), among those that wait and would take the
    account. ``accepts`` says of another step whether it would. A call nobody asks for
    any more, or whose step is no longer waiting, holds no place; nor does one whose
    model has a lane of its own that is full, which waits for that lane and keeps
    nobody else from the account, nor one whose model the account refuses for a while
    (17 December: calls that would have been answered waited behind reviews held for a
    model the subscription refused until the next day), nor one of the steps ``aside``,
    whose sandbox the cluster has no room for now."""
    mine = db.scalar(
        select(ModelCall).where(ModelCall.step_id == step.id, ModelCall.state == "waiting")
    )
    if mine is None:
        # Its ticket could not be written: it has no place in the line, and no call
        # goes to a model without one. It asks again on the next pass.
        return False
    now = datetime.now(UTC)
    lanes = lanes_of(account)
    taken = out_by_model(db, account, now)[1] if lanes else {}

    def full(ticket: ModelCall) -> bool:
        name = (ticket.model or "").strip().lower()
        if model_closed_until(account, name, now) is not None:
            return True
        return name in lanes and taken.get(name, 0) >= lanes[name]

    line = [mine] + [
        ticket
        for ticket, other in db.execute(
            select(ModelCall, SandboxStep)
            .join(SandboxStep, SandboxStep.id == ModelCall.step_id)
            .where(
                ModelCall.door == STEP,
                ModelCall.state == "waiting",
                ModelCall.id != mine.id,
                ModelCall.seen_at >= now - ASKS_WITHIN,
                SandboxStep.state == "pending",
            )
        ).all()
        if other.id not in aside and accepts(other) and not full(ticket)
    ]
    order = _ordered(db, line, account)
    return bool(order) and order[0].id == mine.id


def model_lane_full(db: Session, account: ProviderAccount, model: str) -> bool:
    """Whether the model has a lane of its own on the account that takes no more now."""
    lanes = lanes_of(account)
    name = (model or "").strip().lower()
    if name not in lanes:
        return False
    return out_by_model(db, account, datetime.now(UTC))[1].get(name, 0) >= lanes[name]


def lane_full(db: Session, account: ProviderAccount, model: str, now: datetime) -> bool:
    """Whether a question to that model would wait at the account now: its lane, or
    the lane of the model, has as many out as it takes at once."""
    questions, models = out_by_model(db, account, now)
    if questions >= width_of(account):
        return True
    lanes = lanes_of(account)
    name = (model or "").strip().lower()
    return name in lanes and models.get(name, 0) >= lanes[name]


# --- the line of an account with an API key ----------------------------------------------


def joined(
    sessions: sessionmaker[Session], *, provider: str, model: str, account: UUID
) -> UUID | None:
    """A question joins the lane of an account: its ticket, waiting for its turn."""

    def write() -> UUID:
        asked = _WHO.get() or Who("")
        now = datetime.now(UTC)
        with sessions.begin() as db:
            ticket = ModelCall(
                door=QUESTION,
                provider=provider[:32],
                model=model[:200],
                account_id=account,
                state="waiting",
                klass=class_of(asked.workflow, said=asked.klass),
                workflow=asked.workflow,
                project_id=asked.project,
                run_id=asked.run,
                about=asked.about,
                joined_at=now,
                seen_at=now,
                hold=asked.hold or None,
                hold_key=asked.hold_key,
            )
            db.add(ticket)
            db.flush()
            return ticket.id

    found: UUID | None = _safe(write)
    return found


def enter(
    sessions: sessionmaker[Session],
    ticket: UUID | None,
    account_id: UUID,
    *,
    seconds: float = 600.0,
    probe: bool = False,
) -> Turn:
    """Whether the question is sent now, and otherwise in how many seconds to look again.

    It is sent when the account's lane is open and has room, the lane of its model has
    room where the model has one, and it is among the calls whose turn it is: as many of
    them as the lane has room for, in the order of ``_ordered``. ``probe`` is the call
    the provider sent back, after the time the provider asked for: it goes although the
    lane is still marked closed, and is the one that finds out whether it is open again.
    ``seconds`` is how long the call may take: for that long it holds its place."""
    if ticket is None:
        # Its ticket could not be written: no call goes to a model without one.
        return Turn(False, why="unwritten")
    now = datetime.now(UTC)
    try:
        # The row of the account is locked, so that two processes do not both take the
        # last place; and one process asks one at a time, where a database locks no row.
        with _TURN, sessions.begin() as db:
            account = db.scalar(
                select(ProviderAccount).where(ProviderAccount.id == account_id).with_for_update()
            )
            mine = db.get(ModelCall, ticket)
            if mine is None:
                # Its ticket is gone (the tickets of a day ago are): it is not sent.
                return Turn(False, why="unwritten")
            if mine.state == "out":
                return Turn(True)
            if mine.state != "waiting":
                # Taken away while it waited: its run left the line.
                return Turn(False, why="taken")
            mine.seen_at = now
            if draining(db):
                # The line is being emptied: nothing new is sent, and it keeps its place.
                return Turn(False, DRAIN_POLL_SECONDS, said="emptied")
            if account is None:
                # An account that is no longer there has no lane to wait in.
                refused = _take(db, mine)
                if refused == NOT_YET:
                    return Turn(False, SETTLING_POLL_SECONDS)
                if refused is not None:
                    mine.state, mine.outcome, mine.ended_at = "failed", "held", now
                    return Turn(False, why="held", said=refused)
                mine.state, mine.sent_at = "out", now
                return Turn(True)
            if (
                account.paused
                or account.archived_at is not None
                or account.state not in ("ready", "unchecked", "limited")
            ):
                # Paused, removed or signed out while the question waited: it is not
                # sent there. Its asker is told, and asks elsewhere or later.
                return Turn(False, why="gone")
            until = closed_until(account, now)
            if until is not None and not probe:
                return Turn(False, min((until - now).total_seconds(), CLOSED_POLL_SECONDS))
            out, taken = out_by_model(db, account, now)
            free = width_of(account) - out
            if free <= 0:
                return Turn(False, POLL_SECONDS)
            lanes = lanes_of(account)
            line = [mine] + list(
                db.scalars(
                    select(ModelCall).where(
                        ModelCall.door == QUESTION,
                        ModelCall.state == "waiting",
                        ModelCall.account_id == account.id,
                        ModelCall.id != mine.id,
                        ModelCall.seen_at >= now - ASKS_WITHIN,
                    )
                )
            )
            admitted: list[UUID] = []
            for waiting in _ordered(db, line, account):
                if len(admitted) >= free:
                    break
                name = (waiting.model or "").strip().lower()
                if name in lanes:
                    if taken.get(name, 0) >= lanes[name]:
                        # It waits for its model's lane, and keeps nobody else back.
                        continue
                    taken[name] = taken.get(name, 0) + 1
                admitted.append(waiting.id)
            if mine.id not in admitted:
                return Turn(False, POLL_SECONDS)
            # Its turn: it takes what it holds of the project's review tokens now. Where
            # the project has no room for it, it is not sent, and its place goes to the
            # next call.
            refused = _take(db, mine)
            if refused == NOT_YET:
                return Turn(False, SETTLING_POLL_SECONDS)
            if refused is not None:
                mine.state, mine.outcome, mine.ended_at = "failed", "held", now
                return Turn(False, why="held", said=refused)
            mine.state, mine.sent_at = "out", now
            # A provider's library may ask up to three times within one call.
            mine.held_until = now + timedelta(seconds=3 * max(30.0, seconds) + 60.0)
            return Turn(True)
    except Exception as error:  # noqa: BLE001 - a line that cannot be read sends nothing
        # The ticket would not say that the call is out: it waits, and looks again.
        LOG.warning("model_call_line_failed", error=str(error)[:300])
        return Turn(False, UNREAD_POLL_SECONDS)


def back(
    sessions: sessionmaker[Session],
    ticket: UUID | None,
    account_id: UUID,
    *,
    pause: float,
    reason: str,
) -> None:
    """The provider said it is busy. The account's lane is closed for as long as it
    asked, for every call that waits there, and the call that was refused waits again,
    in front of the ones that were never sent."""

    def write() -> None:
        now = datetime.now(UTC)
        until = now + timedelta(seconds=max(0.0, pause))
        with sessions.begin() as db:
            account = db.scalar(
                select(ProviderAccount).where(ProviderAccount.id == account_id).with_for_update()
            )
            if account is not None:
                closed = closed_until(account, now)
                if closed is None or closed < until:
                    account.limited_until = until
                account.state, account.state_reason = "limited", reason[:300] or None
                account.checked_at = now
            mine = db.get(ModelCall, ticket) if ticket is not None else None
            if mine is not None and mine.state == "out":
                mine.state, mine.sent_at, mine.held_until = "waiting", None, None
                # It waits again, and a call that waits holds nothing.
                _give_back(db, mine)
                # Its asker sleeps until the lane opens and looks after it then: it
                # keeps its place in front for that long.
                mine.returned_at, mine.seen_at = now, until

    _safe(write)
    _moved()


def opened(sessions: sessionmaker[Session], account_id: UUID) -> None:
    """The provider answered the call it had refused: its lane is open again, whatever
    time it was closed until."""

    def write() -> None:
        with sessions.begin() as db:
            account = db.get(ProviderAccount, account_id)
            if account is not None and account.state == "limited":
                account.state, account.state_reason, account.limited_until = "ready", None, None
                account.checked_at = datetime.now(UTC)

    _safe(write)
    _moved()


def mark(sessions: sessionmaker[Session], run: UUID, action: str) -> dict[str, Any]:
    """Say of a run where it stands in the line: ``front``, ``hold``, or ``release``
    (it takes its turn again). Returns the mark it has now."""
    wanted = {"front": "front", "hold": "held", "release": None}
    if action not in wanted:
        raise ValueError("A run is put in front, held, or let go")
    with sessions.begin() as db:
        row = db.get(ModelCallMark, run)
        if wanted[action] is None:
            if row is not None:
                db.delete(row)
        elif row is None:
            db.add(ModelCallMark(run_id=run, mark=wanted[action], marked_at=datetime.now(UTC)))
        else:
            row.mark, row.marked_at = str(wanted[action]), datetime.now(UTC)
        return {"run_id": str(run), "mark": wanted[action]}


def hold_for_step(db: Session, step: SandboxStep, run: Any, model: str) -> str | None:
    """A step is about to be given its account: its call takes what it holds of the
    project's review tokens now. Why it may not, where the project has no room: the
    step is then given no account, and its ticket is closed."""
    ticket = step_waits(db, step, run, model)
    refused = _take(db, ticket)
    if refused is not None and refused != NOT_YET:
        ticket.state, ticket.outcome, ticket.ended_at = "failed", "held", datetime.now(UTC)
    return refused


def step_sent(
    db: Session, step: SandboxStep, run: Any, model: str, account: ProviderAccount
) -> None:
    ticket = step_waits(db, step, run, model)
    ticket.state, ticket.sent_at = "out", datetime.now(UTC)
    ticket.account_id, ticket.provider = account.id, account.provider[:32]


def step_left(db: Session, step: SandboxStep) -> None:
    """A step that does not begin for now (its run is paused) leaves the line: what it
    has waiting is closed, and it joins again when it asks for an account."""
    now = datetime.now(UTC)
    left = False
    for ticket in db.scalars(
        select(ModelCall).where(ModelCall.step_id == step.id, ModelCall.state == "waiting")
    ):
        ticket.state, ticket.outcome, ticket.ended_at = "failed", "taken", now
        _give_back(db, ticket)
        left = True
    if left:
        _moved()


def step_back(db: Session, step: SandboxStep) -> None:
    """A step that was given an account goes back to waiting (refused by a limit, say):
    its call is back in the line, in its place, with no account and nothing held. Left
    out, it stayed out for good (17 December: #413's review, refused at 12:42, counted as
    out on the subscription for an hour, so the line was never empty and the account
    looked busy)."""
    now = datetime.now(UTC)
    back = False
    for ticket in db.scalars(
        select(ModelCall).where(ModelCall.step_id == step.id, ModelCall.state == "out")
    ):
        ticket.state, ticket.sent_at, ticket.account_id = "waiting", None, None
        ticket.returned_at = now
        _give_back(db, ticket)
        back = True
    if back:
        _moved()


def step_ended(db: Session, step: SandboxStep, state: str, outcome: str) -> None:
    for ticket in db.scalars(
        select(ModelCall).where(ModelCall.step_id == step.id, ModelCall.state.in_(OPEN))
    ):
        used = step.usage if isinstance(step.usage, dict) else {}
        counted = [used.get(key) for key in ("input", "output")]
        ticket.tokens = (
            sum(int(value) for value in counted if isinstance(value, int))
            if any(isinstance(value, int) for value in counted)
            else None
        )
        ticket.state = "done" if state == "succeeded" else "failed"
        ticket.outcome = "" if state == "succeeded" else outcome[:40]
        ticket.ended_at = datetime.now(UTC)


def _when(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


# --- a lane that stands still ---------------------------------------------------------

# A call is out for too long when it is out this many times as long as calls of its lane
# take, and never before the least; where nobody knows how long a call takes there, after
# the time a lane with no history is given.
STILL_TIMES: Final = 4
STILL_LEAST: Final = timedelta(minutes=20)
STILL_UNKNOWN: Final = timedelta(hours=2)
# A lane that is closed for longer than this is said, and so is a line that was emptied
# and not let go.
STILL_CLOSED: Final = timedelta(hours=1)
# Calls wait and none was sent for this long: the line only grows.
STILL_GROWS: Final = timedelta(minutes=20)


def _lasting(seconds: float) -> str:
    minutes = int(seconds // 60)
    if minutes < 90:
        return f"{max(minutes, 1)} minute{'' if minutes == 1 else 's'}"
    hours = minutes / 60
    return f"{hours:.0f} hours" if hours >= 10 else f"{hours:.1f} hours".replace(".0 ", " ")


def still(db: Session, now: datetime | None = None) -> list[dict[str, Any]]:
    """The lanes that stand still, each with what is wrong and since when: a call that
    is out for far longer than calls of its lane take; a lane that takes nothing for more
    than an hour; calls that wait while none is sent. Nothing here changes anything: it
    is what the page says and the administrator is told."""
    now = now or datetime.now(UTC)
    found: list[dict[str, Any]] = []

    def say(
        lane: str, name: str, kind: str, since: datetime | None, text: str, **more: Any
    ) -> None:
        found.append(
            {
                "lane": lane,
                "name": name,
                "kind": kind,
                "since": _when(since),
                "text": text,
                **more,
            }
        )

    switch = db.get(ModelLine, 1)
    emptied = bool(switch is not None and switch.draining)
    if emptied and switch is not None and switch.since is not None:
        lasted = (_naive(now) - _naive(switch.since)).total_seconds()
        if lasted > STILL_CLOSED.total_seconds():
            say(
                "line",
                "The line",
                "emptied",
                switch.since,
                f"The line of calls has been emptied for {_lasting(lasted)}: no call is sent "
                "to any model until it is let go again, under Calls.",
            )
    accounts = {
        account.id: account
        for account in db.scalars(
            select(ProviderAccount).where(ProviderAccount.archived_at.is_(None))
        )
    }
    waiting: dict[str, list[ModelCall]] = {}
    out: dict[UUID, list[ModelCall]] = {}
    for ticket in db.scalars(select(ModelCall).where(ModelCall.state.in_(OPEN))):
        if ticket.state == "out" and ticket.account_id is not None:
            out.setdefault(ticket.account_id, []).append(ticket)
        elif ticket.state == "waiting":
            where = str(ticket.account_id) if ticket.account_id else "provider:" + ticket.provider
            waiting.setdefault(where, []).append(ticket)
    last_sent = {
        account: sent
        for account, sent in db.execute(
            select(ModelCall.account_id, func.max(ModelCall.sent_at))
            .where(ModelCall.account_id.is_not(None), ModelCall.sent_at.is_not(None))
            .group_by(ModelCall.account_id)
        )
    }
    steps = [ticket.step_id for tickets in out.values() for ticket in tickets if ticket.step_id]
    step_names: dict[UUID, str] = (
        {
            key: name
            for key, name in db.execute(
                select(SandboxStep.id, SandboxStep.name).where(SandboxStep.id.in_(steps))
            )
        }
        if steps
        else {}
    )
    of_step: dict[str, float | None] = {}

    def usually(ticket: ModelCall, of_lane: float | None) -> tuple[float | None, str]:
        """How long a call like this one takes, and in words by what it is measured: by
        the steps of its name where it is a step that has been run before, else by the
        calls of its lane."""
        name = step_names.get(ticket.step_id) if ticket.step_id else None
        if name is not None:
            if name not in of_step:
                of_step[name] = _typical_of_step(db, name, now)
            own = of_step[name]
            if own is not None:
                return own, f"the step “{name}” takes about {_lasting(own)}"
        if of_lane is not None:
            return of_lane, f"calls there take about {_lasting(of_lane)}"
        return None, "nobody knows yet how long a call takes there"

    for account_id, account in accounts.items():
        typical = _typical(db, [account_id], now)
        late = []
        for ticket in out.get(account_id, []):
            if ticket.sent_at is None:
                continue
            lasted = (_naive(now) - _naive(ticket.sent_at)).total_seconds()
            takes, usual = usually(ticket, typical)
            allowed = (
                max(STILL_LEAST.total_seconds(), STILL_TIMES * takes)
                if takes is not None
                else STILL_UNKNOWN.total_seconds()
            )
            if lasted > allowed:
                late.append((ticket, lasted, usual))
        if late:
            ticket, lasted, usual = max(late, key=lambda entry: entry[1])
            say(
                str(account_id),
                account.name,
                "out_long",
                ticket.sent_at,
                f"A call to {account.name} has been out for {_lasting(lasted)}; {usual}."
                + (f" It is for: {ticket.about}." if ticket.about else ""),
                run_id=str(ticket.run_id) if ticket.run_id else None,
                calls=len(late),
            )
        until = closed_until(account, now)
        if until is not None and (until - now) > STILL_CLOSED:
            say(
                str(account_id),
                account.name,
                "closed",
                None,
                f"{account.name} takes no call for another "
                + _lasting((until - now).total_seconds())
                + (f": {account.state_reason}" if account.state_reason else "."),
                until=_when(until),
                waiting=len(waiting.get(str(account_id), [])),
            )
        mine = waiting.get(str(account_id), [])
        if not mine or emptied or until is not None:
            # What waits for a closed lane, or while the line is emptied, waits for that.
            continue
        oldest = min(ticket.joined_at for ticket in mine)
        waited = (_naive(now) - _naive(oldest)).total_seconds()
        sent = last_sent.get(account_id)
        quiet = (_naive(now) - _naive(sent)).total_seconds() if sent is not None else waited
        if min(waited, quiet) > STILL_GROWS.total_seconds():
            why = " It is paused." if account.paused else ""
            say(
                str(account_id),
                account.name,
                "grows",
                oldest,
                f"{len(mine)} call{'s wait' if len(mine) != 1 else ' waits'} for {account.name} "
                f"and none was sent for {_lasting(min(waited, quiet))}.{why}",
                waiting=len(mine),
            )
    for where, mine in waiting.items():
        if not where.startswith("provider:") or emptied:
            continue
        oldest = min(ticket.joined_at for ticket in mine)
        waited = (_naive(now) - _naive(oldest)).total_seconds()
        if waited > STILL_GROWS.total_seconds():
            provider = where.split(":", 1)[1]
            say(
                where,
                "Waiting for an account of " + provider,
                "grows",
                oldest,
                f"{len(mine)} call{'s have' if len(mine) != 1 else ' has'} waited for an "
                f"account of {provider} for {_lasting(waited)}: none is free, or none is "
                "signed in.",
                waiting=len(mine),
            )
    return found


def still_inbox(sessions: sessionmaker[Session]) -> list[dict[str, Any]]:
    """The lanes that stand still, as entries of what waits for the administrator."""
    with sessions() as db:
        return [
            {
                "kind": "lane_still",
                "project": None,
                "project_name": None,
                "section": None,
                "count": 1,
                "detail": entry["text"],
                "lane": entry["name"],
                "still": entry["kind"],
                "since": entry["since"],
                "ref": ":".join(
                    (entry["lane"], entry["kind"], entry["since"] or entry.get("until") or "")
                ),
            }
            for entry in still(db)
        ]


def of_run(sessions: sessionmaker[Session], run: UUID) -> dict[str, Any]:
    """Where a run stands in the line of calls, for its own page: its calls that are out
    and that wait, each with the account it is for; what goes before the first of them
    that waits; and what the administrator said of the run's turn."""
    now = datetime.now(UTC)
    with sessions() as db:
        mine = db.scalars(
            select(ModelCall)
            .where(ModelCall.run_id == run, ModelCall.state.in_(OPEN))
            .order_by(ModelCall.joined_at)
        ).all()
        names = {
            account.id: account.name
            for account in db.scalars(
                select(ProviderAccount).where(
                    ProviderAccount.id.in_({t.account_id for t in mine if t.account_id})
                )
            )
        }
        said = db.get(ModelCallMark, run)
        stands = ahead(db, run, now)
        return {
            "mark": said.mark if said is not None else None,
            "out": sum(ticket.state == "out" for ticket in mine),
            "waiting": sum(ticket.state == "waiting" for ticket in mine),
            "in_front": stands["in_front"] if stands else None,
            "about_seconds": stands["about_seconds"] if stands else None,
            "why": stands["why"] if stands else "",
            "emptied": draining(db),
            "calls": [
                {
                    "state": ticket.state,
                    "account": names.get(ticket.account_id) if ticket.account_id else None,
                    "provider": ticket.provider,
                    "model": ticket.model,
                    "about": ticket.about,
                    "since": _when(ticket.sent_at if ticket.state == "out" else ticket.joined_at),
                }
                for ticket in mine
            ],
        }


def _seconds(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return round(
        max(0.0, (end.replace(tzinfo=None) - start.replace(tzinfo=None)).total_seconds()), 1
    )


def _most_at_once(spans: list[tuple[datetime, datetime]]) -> int:
    """The most calls that were out at the same moment."""
    events = sorted(
        [(start.replace(tzinfo=None), 1) for start, _ in spans]
        + [(end.replace(tzinfo=None), -1) for _, end in spans],
        key=lambda event: (event[0], event[1]),
    )
    most = out = 0
    for _at, change in events:
        out += change
        most = max(most, out)
    return most


def listing(sessions: sessionmaker[Session], *, hours: int = 24) -> dict[str, Any]:
    """What is out and what waits now, lane by lane, and what the last hours were like:
    how many calls, how many at once, how long a call took and waited, how many failed."""
    now = datetime.now(UTC)
    since = now - timedelta(hours=max(1, min(hours, 24 * 7)))
    with sessions.begin() as db:
        tidy(db, now)
        db.execute(
            delete(ModelCall)
            .where(ModelCall.joined_at < now - KEPT)
            .execution_options(synchronize_session=False)
        )
        db.flush()
        accounts = {
            account.id: account
            for account in db.scalars(
                select(ProviderAccount).where(ProviderAccount.archived_at.is_(None))
            )
        }
        tickets = db.scalars(
            select(ModelCall)
            .where((ModelCall.joined_at >= since) | ModelCall.state.in_(OPEN))
            .order_by(ModelCall.joined_at.desc())
            .limit(READ)
        ).all()

        def lane_of(ticket: ModelCall) -> str:
            return str(ticket.account_id) if ticket.account_id else "provider:" + ticket.provider

        lanes: dict[str, dict[str, Any]] = {}
        for account in accounts.values():
            subscription = account.provider in SUBSCRIPTIONS and account.sealed_key is None
            until = closed_until(account, now)
            lanes[str(account.id)] = {
                "id": str(account.id),
                "name": account.name,
                "provider": account.provider,
                "kind": "subscription" if subscription else "api",
                # How many it takes at once: the sandboxes of a subscription's account,
                # the questions of an account with an API key.
                "width": account.max_concurrent if subscription else width_of(account),
                "paused": bool(account.paused),
                # Its provider said it is busy, or its subscription said until when it
                # is limited: nothing is sent to it before then.
                "closed_until": _when(until),
                "closed_why": account.state_reason if until is not None else None,
                # The models that have a lane of their own, narrower than the account's.
                "model_lanes": account.model_lanes if isinstance(account.model_lanes, dict) else {},
                # The models it refuses for now while it takes the others: {model: until}.
                "closed_models": open_models(account, now),
            }
        spans: dict[str, list[tuple[datetime, datetime]]] = {}
        for ticket in tickets:
            key = lane_of(ticket)
            lane = lanes.setdefault(
                key,
                {
                    "id": None,
                    "name": "Waiting for an account of " + ticket.provider,
                    "provider": ticket.provider,
                    "kind": "waiting",
                    "width": None,
                    "paused": False,
                    "closed_until": None,
                    "closed_why": None,
                    "model_lanes": {},
                },
            )
            lane.setdefault("out", 0)
            lane.setdefault("waiting", 0)
            lane.setdefault("calls", 0)
            lane.setdefault("failed", 0)
            lane.setdefault("busy", 0)
            lane.setdefault("took", [])
            lane.setdefault("waited", [])
            lane.setdefault("models", {})
            if ticket.state == "out":
                lane["out"] += 1
            elif ticket.state == "waiting":
                lane["waiting"] += 1
            if ticket.sent_at is not None:
                lane["calls"] += 1
                lane["models"][ticket.model or "?"] = lane["models"].get(ticket.model or "?", 0) + 1
                waited = _seconds(ticket.joined_at, ticket.sent_at)
                if waited is not None:
                    lane["waited"].append(waited)
                spans.setdefault(key, []).append((ticket.sent_at, ticket.ended_at or now))
            if ticket.state in ("failed", "lost"):
                lane["failed"] += 1
                lane["busy"] += ticket.outcome == "busy"
            took = _seconds(ticket.sent_at, ticket.ended_at)
            if took is not None:
                lane["took"].append(took)

        def middle(values: list[float]) -> float | None:
            ordered = sorted(values)
            return ordered[len(ordered) // 2] if ordered else None

        shown = []
        for key, lane in lanes.items():
            took, waited = lane.pop("took", []), lane.pop("waited", [])
            shown.append(
                {
                    **{"out": 0, "waiting": 0, "calls": 0, "failed": 0, "busy": 0, "models": {}},
                    **lane,
                    "most_at_once": _most_at_once(spans.get(key, [])),
                    "seconds": middle(took),
                    "waited": middle(waited),
                    "longest_wait": max(waited) if waited else None,
                }
            )
        shown.sort(
            key=lambda lane: (-(lane["out"] + lane["waiting"]), -lane["calls"], lane["name"])
        )

        def row(ticket: ModelCall) -> dict[str, Any]:
            account = accounts.get(ticket.account_id) if ticket.account_id else None
            return {
                "id": str(ticket.id),
                "door": ticket.door,
                "state": ticket.state,
                "provider": ticket.provider,
                "model": ticket.model,
                "account": account.name if account else None,
                "workflow": ticket.workflow,
                "klass": ticket.klass,
                "about": ticket.about,
                "run_id": str(ticket.run_id) if ticket.run_id else None,
                "joined_at": _when(ticket.joined_at),
                "sent_at": _when(ticket.sent_at),
                "ended_at": _when(ticket.ended_at),
                "waited": _seconds(ticket.joined_at, ticket.sent_at),
                "took": _seconds(ticket.sent_at, ticket.ended_at),
                "outcome": ticket.outcome,
                "tokens": ticket.tokens,
            }

        open_now = [row(ticket) for ticket in tickets if ticket.state in OPEN]
        open_now.sort(key=lambda entry: entry["joined_at"] or "")
        # The runs that have calls in the line, and those the administrator marked: how
        # many of each are out and wait, the class of their turn, and their mark.
        marked: dict[UUID, str] = {
            marked_run: said
            for marked_run, said in db.execute(select(ModelCallMark.run_id, ModelCallMark.mark))
        }
        in_line: dict[UUID, dict[str, Any]] = {}
        for ticket in tickets:
            if ticket.run_id is None or (ticket.state not in OPEN and ticket.run_id not in marked):
                continue
            run = in_line.setdefault(
                ticket.run_id,
                {
                    "run_id": str(ticket.run_id),
                    "workflow": ticket.workflow,
                    "klass": ticket.klass or "run",
                    "says": CLASS_SAYS.get(ticket.klass or "run", ""),
                    "out": 0,
                    "waiting": 0,
                    "mark": marked.get(ticket.run_id),
                    "since": _when(ticket.joined_at),
                },
            )
            run["out"] += ticket.state == "out"
            run["waiting"] += ticket.state == "waiting"
            run["since"] = min(run["since"], _when(ticket.joined_at) or run["since"])
        for marked_run, said in marked.items():
            in_line.setdefault(
                marked_run,
                {
                    "run_id": str(marked_run),
                    "workflow": "",
                    "klass": "run",
                    "says": "",
                    "out": 0,
                    "waiting": 0,
                    "mark": said,
                    "since": None,
                },
            )
        for waiting_run, entry in in_line.items():
            # How many calls go before the first of its own, and about how long that is.
            stands = ahead(db, waiting_run, now) if entry["waiting"] else None
            entry["in_front"] = stands["in_front"] if stands else None
            entry["about_seconds"] = stands["about_seconds"] if stands else None
        # Who is in each lane: the runs that have calls out of it or waiting for it.
        by_lane: dict[str, dict[str, dict[str, Any]]] = {}
        for ticket in tickets:
            if ticket.state not in OPEN:
                continue
            who_key = str(ticket.run_id) if ticket.run_id else "none:" + (ticket.workflow or "")
            entry = by_lane.setdefault(lane_of(ticket), {}).setdefault(
                who_key,
                {
                    "run_id": str(ticket.run_id) if ticket.run_id else None,
                    "workflow": ticket.workflow,
                    "klass": ticket.klass or "run",
                    "out": 0,
                    "waiting": 0,
                },
            )
            entry["out"] += ticket.state == "out"
            entry["waiting"] += ticket.state == "waiting"
        standing = still(db, now)
        for lane in shown:
            key = lane["id"] or "provider:" + lane["provider"]
            lane["in_line"] = sorted(
                by_lane.get(key, {}).values(),
                key=lambda entry: (CLASSES.index(entry["klass"]), -entry["out"], -entry["waiting"]),
            )
            lane["still"] = [entry for entry in standing if entry["lane"] == key]
        switch = db.get(ModelLine, 1)
        emptied = bool(switch is not None and switch.draining)
        return {
            "hours": hours,
            # What stands still, of every lane and of the line itself.
            "still": standing,
            "since": _when(since),
            # Every call waits its turn in the lane of its account: a subscription's and
            # an API key's alike.
            "holding": True,
            # The one switch: while the line is being emptied nothing new is sent, and
            # what is out comes back. With nothing out, a deployment loses no call.
            "line": {
                "draining": emptied,
                "since": _when(switch.since) if switch is not None and emptied else None,
                "out": sum(ticket.state == "out" for ticket in tickets),
                "waiting": sum(ticket.state == "waiting" for ticket in tickets),
            },
            "lanes": shown,
            "runs": sorted(
                in_line.values(),
                key=lambda run: (CLASSES.index(run["klass"]), run["since"] or ""),
            ),
            "open": open_now,
            "recent": [row(ticket) for ticket in tickets if ticket.state not in OPEN][:100],
            "counted": len(tickets),
            "unnamed": sum(1 for ticket in tickets if not ticket.workflow),
        }
