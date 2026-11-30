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
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import structlog
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.db.models import ModelCall, ModelCallMark, ProviderAccount, SandboxStep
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
        return Who(
            str(data["workflow"])[:64],
            key("project"),
            key("run"),
            str(data.get("about") or ""),
            klass=klass if klass in CLASSES else "",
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


@contextlib.contextmanager
def asking(
    workflow: str,
    *,
    project: UUID | None = None,
    run: UUID | None = None,
    about: str = "",
    patient: bool = False,
    klass: str = "",
) -> Iterator[None]:
    """What is asked inside is asked by this. An asker that is named already, further
    out, keeps its name: it knows better what the call is for."""
    if _WHO.get() is not None:
        yield
        return
    token = _WHO.set(Who(workflow[:64], project, run, about[:300], patient, klass))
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

    _safe(write)


def quietly(db: Session, write: Any, *given: Any) -> None:
    """Write a ticket inside what else the session does, so that a ticket that cannot
    be written takes nothing else with it: a step still gets its account."""
    try:
        with db.begin_nested():
            write(db, *given)
    except Exception as error:  # noqa: BLE001 - never the step's failure
        LOG.warning("model_call_ticket_failed", error=str(error)[:300])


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
        )
        db.add(ticket)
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


def first_in_line(db: Session, step: SandboxStep, account: ProviderAccount, accepts: Any) -> bool:
    """Whether an account that has room goes to this step's call: whether it is the
    call whose turn it is, among those that wait and would take the account.
    ``accepts`` says of another step whether it would.

    Whose turn it is: a run the administrator put in front, before the others; then
    the highest class that waits, but one call in every ``LOWEST_EVERY`` the lowest;
    within that, the runs in turn, the one served longest ago first; of one run, the
    call that joined first. A run that is held has no turn. A call nobody asks for any
    more, or whose step is no longer waiting, holds no place."""
    mine = db.scalar(
        select(ModelCall).where(ModelCall.step_id == step.id, ModelCall.state == "waiting")
    )
    if mine is None:
        # Its ticket could not be written: nothing holds it back.
        return True
    asked_since = datetime.now(UTC) - ASKS_WITHIN
    line = [mine] + [
        ticket
        for ticket, other in db.execute(
            select(ModelCall, SandboxStep)
            .join(SandboxStep, SandboxStep.id == ModelCall.step_id)
            .where(
                ModelCall.door == STEP,
                ModelCall.state == "waiting",
                ModelCall.id != mine.id,
                ModelCall.seen_at >= asked_since,
                SandboxStep.state == "pending",
            )
        ).all()
        if accepts(other)
    ]
    runs = {ticket.run_id for ticket in line if ticket.run_id is not None}
    marks: dict[UUID | None, str] = {}
    if runs:
        for key, said in db.execute(
            select(ModelCallMark.run_id, ModelCallMark.mark).where(ModelCallMark.run_id.in_(runs))
        ):
            marks[key] = said
    if marks.get(mine.run_id) == "held":
        return False
    line = [ticket for ticket in line if marks.get(ticket.run_id) != "held"]
    front = [ticket for ticket in line if marks.get(ticket.run_id) == "front"]
    if front:
        line = front
    else:

        def rank(ticket: ModelCall) -> int:
            return CLASSES.index(ticket.klass) if ticket.klass in CLASSES else CLASSES.index("run")

        waiting = sorted({rank(ticket) for ticket in line})
        sent = db.scalar(
            select(func.count())
            .select_from(ModelCall)
            .where(ModelCall.account_id == account.id, ModelCall.sent_at.is_not(None))
        )
        lowest = len(waiting) > 1 and (sent or 0) % LOWEST_EVERY == LOWEST_EVERY - 1
        turn = waiting[-1] if lowest else waiting[0]
        line = [ticket for ticket in line if rank(ticket) == turn]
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

    chosen: ModelCall = min(line, key=place)
    return chosen.id == mine.id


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


def step_sent(
    db: Session, step: SandboxStep, run: Any, model: str, account: ProviderAccount
) -> None:
    ticket = step_waits(db, step, run, model)
    ticket.state, ticket.sent_at = "out", datetime.now(UTC)
    ticket.account_id, ticket.provider = account.id, account.provider[:32]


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
        # A step that ended without its ticket being closed is closed here: the page
        # says what is out, not what once was.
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
                ModelCall.sent_at < now - timedelta(hours=2),
            )
        ):
            ticket.state, ticket.ended_at, ticket.outcome = "lost", now, "never came back"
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
            lanes[str(account.id)] = {
                "id": str(account.id),
                "name": account.name,
                "provider": account.provider,
                "kind": "subscription" if subscription else "api",
                # How many it takes at once today: set for a subscription's account,
                # and nothing holds an API account back.
                "width": account.max_concurrent if subscription else None,
                "paused": bool(account.paused),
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
        return {
            "hours": hours,
            "since": _when(since),
            # Calls to a subscription wait their turn for an account, in the order they
            # joined. Calls to an API account are not held back yet.
            "holding": True,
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
