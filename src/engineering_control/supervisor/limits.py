"""The limits of tokens and of money that hold a project's reviews, and what raises them.

A project's reviews (typing an issue, weighing a bug, sorting, the checks of Organize,
what the code says of an Issue) stop at limits the administrator set: what they may cost
a month, the tokens they may use in all, and the tokens one run of them may use. Until
13 December 2026 only the administrator raised one, under Reviews, Settings; a project
whose limit was reached stood still until they looked. The administrator then said that
the supervisor raises a limit of tokens or of money by itself, and answers for it.

What it may do is decided here, by rule, and no model is asked whether:

- a limit is raised, never lowered, and never one the administrator set to nothing:
  that is a decision, not a limit that ran out;
- a limit that is counted against what was used (dollars a month, the project's tokens)
  is raised only when it is reached or nearly (``NEAR``): not ahead of need;
- one raise at most doubles a limit (``STEP``), or, where a question waits that needs
  more than that, gives what it needs and the same again;
- no limit goes beyond what its form in the console takes;
- the supervisor raises the same limit of a project at most ``A_DAY`` times within a
  day by itself. A limit that was doubled twice in a day and is reached again is not a
  limit that was set too low: something spends, and that is the administrator's to see.

Every raise is in the supervisor's record with its reason, what the limit was and what
it is, and the day's digest counts them. A raise is undone by setting the number back
under Reviews, Settings.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from engineering_control.dashboard import review_budget, review_settings
from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    active_project,
)
from engineering_control.db.models import (
    ProjectRecord,
    ProjectReviewBudget,
    ReviewSettings,
    SupervisorAction,
)

TOOL: Final = "raise_limit"
# One raise at most doubles a limit.
STEP: Final = 2
# A limit counted against use is raised when four fifths of it are used.
NEAR: Final = 0.8
# How often the supervisor raises one limit of a project by itself within a day.
A_DAY: Final = 2
DAY: Final = timedelta(hours=24)
# What the form under Reviews, Settings takes for the dollars a month.
DOLLARS_AT_MOST: Final = 1000.0
# What the form takes for the project's review tokens.
TOKENS_AT_MOST: Final = 9_007_199_254_740_991


@dataclass(frozen=True)
class Limit:
    key: str
    unit: str
    what: str
    # The number of the reviews it is kept as; none for the two that are counted.
    number: str | None = None


LIMITS: Final[dict[str, Limit]] = {
    limit.key: limit
    for limit in (
        Limit("review_dollars", "$", "What the project's reviews may cost a month."),
        Limit("review_tokens", "tokens", "The tokens the project's reviews may use in all."),
        Limit(
            "review_run_tokens",
            "tokens",
            review_settings.NUMBERS["run_tokens"].what,
            "run_tokens",
        ),
        Limit(
            "evidence_run_tokens",
            "tokens",
            review_settings.NUMBERS["evidence_tokens"].what,
            "evidence_tokens",
        ),
        Limit(
            "doubt_dollars",
            "$",
            review_settings.NUMBERS["doubt_dollars"].what,
            "doubt_dollars",
        ),
    )
}


def _amount(limit: Limit, value: float) -> float | int:
    return round(float(value), 2) if limit.unit == "$" else int(value)


def said(limit: Limit, value: float | None) -> str:
    """A value of the limit as it is written."""
    if value is None:
        return "no limit"
    return f"${value:,.2f}" if limit.unit == "$" else f"{int(value):,} tokens"


def one(db: Session, project: ProjectRecord, key: str, *, fresh: bool = True) -> dict[str, Any]:
    """How one limit of the project stands: what it is set to, what was used where that
    is counted, whether it is reached, what it holds back, and the most one raise by the
    supervisor may set it to. ``most`` none: it is not the supervisor's to raise now,
    and ``why_not`` says why. ``fresh`` false takes what the reviews cost as it was added up
    within the last seconds."""
    limit = LIMITS.get(key)
    if limit is None:
        raise ProjectInvalid(f"There is no limit {key}. The limits are: {', '.join(LIMITS)}.")
    found: dict[str, Any] = {
        "limit": key,
        "what": limit.what,
        "unit": limit.unit,
        "used": None,
        "reached": False,
        "holds": None,
        "most": None,
        "why_not": None,
    }
    mine = review_settings.of(db, project.id)
    ceiling: float
    needs = 0.0
    if key == "review_dollars":
        spent, since = review_settings.spent(db, project.id, fresh=fresh)
        set_to: float | None = float(mine.dollars)
        found.update(used=round(spent, 2), since=since.isoformat())
        found["reached"] = spent >= NEAR * mine.dollars
        found["holds"] = review_settings.over(db, project.id)
        ceiling = DOLLARS_AT_MOST
    elif key == "review_tokens":
        row = db.get(ProjectReviewBudget, project.id)
        set_to = float(row.token_limit) if row is not None else None
        ceiling = float(TOKENS_AT_MOST)
        if row is not None:
            taken = int(row.used) + int(row.reserved)
            found.update(used=taken)
            found["reached"] = row.required is not None or taken >= NEAR * row.token_limit
            if row.required is not None:
                room = max(int(row.token_limit) - taken, 0)
                found["holds"] = (
                    f"A question that holds {int(row.required):,} tokens waits, and "
                    f"{room:,} are left."
                )
                needs = float(taken + 2 * int(row.required))
    else:
        known = review_settings.NUMBERS[str(limit.number)]
        set_to = mine.number(str(limit.number))
        ceiling = float(known.high)
        # What one run may use is not counted against anything here: the run that
        # stopped at it says so, and the dollars a month hold what all of them cost.
        found["reached"] = True
    found["set_to"] = _amount(limit, set_to) if set_to is not None else None
    if set_to is None:
        found["why_not"] = "The project has no such limit: nothing is held by it."
    elif set_to <= 0:
        found["why_not"] = (
            "The administrator set it to nothing. That is a decision, not a limit that "
            "ran out: it is theirs to change."
        )
    elif not found["reached"]:
        found["why_not"] = (
            f"It is not reached: {said(limit, found['used'])} of {said(limit, set_to)} "
            "are used. A limit is raised when four fifths of it are used, not before."
        )
    elif set_to >= ceiling:
        found["why_not"] = f"It is at the most it can be set to ({said(limit, ceiling)})."
    else:
        found["most"] = _amount(limit, min(max(STEP * set_to, needs), ceiling))
    return found


def raised_lately(db: Session, project: ProjectRecord, key: str, now: datetime) -> int:
    """How often the supervisor raised that limit of the project by itself within a day."""
    return sum(
        1
        for (arguments,) in db.execute(
            select(SupervisorAction.arguments).where(
                SupervisorAction.tool == TOOL,
                SupervisorAction.outcome == "applied",
                SupervisorAction.project_id == project.id,
                SupervisorAction.created_at > now - DAY,
            )
        )
        if isinstance(arguments, dict) and arguments.get("limit") == key
    )


def shown(db: Session, project: ProjectRecord, now: datetime | None = None) -> list[dict[str, Any]]:
    """Every limit of the project's reviews, as the supervisor is told it."""
    now = now or datetime.now(UTC)
    listed = []
    for key in LIMITS:
        found = one(db, project, key)
        found["raised_within_a_day"] = raised_lately(db, project, key, now)
        listed.append(found)
    return listed


def held(db: Session, project: ProjectRecord) -> list[dict[str, Any]]:
    """The limits that hold the project's reviews back right now, each with what it
    says. Read by rule; this is what calls for the supervisor."""
    return [
        {
            "limit": found["limit"],
            "set_to": found["set_to"],
            "used": found["used"],
            "holds": found["holds"],
            "most": found["most"],
        }
        for found in (
            one(db, project, key, fresh=False) for key in ("review_dollars", "review_tokens")
        )
        if found["holds"]
    ]


def wanted(found: dict[str, Any], to: Any) -> float | int:
    """The value a limit is to be raised to, checked against how it stands. Says why
    not where it cannot be."""
    limit = LIMITS[str(found["limit"])]
    if isinstance(to, bool) or not isinstance(to, int | float):
        raise ProjectInvalid("Say what the limit is raised to, as a number.")
    if found["most"] is None:
        raise ProjectConflict(str(found["why_not"]))
    value = _amount(limit, to)
    if limit.unit != "$" and value != to:
        raise ProjectInvalid("Tokens are a whole number.")
    if value <= found["set_to"]:
        raise ProjectInvalid(
            f"It is {said(limit, found['set_to'])} now. A limit is raised here, never "
            "lowered: lowering one is the administrator's."
        )
    if value > found["most"]:
        raise ProjectInvalid(
            f"One raise sets it to at most {said(limit, found['most'])}: it is "
            f"{said(limit, found['set_to'])} now."
        )
    return value


def raise_to(sessions: sessionmaker[Session], name: str, key: str, to: Any) -> dict[str, Any]:
    """Raise one limit of the project's reviews. What was on hold for it goes on by
    itself where its worker asks again; a run of a check that stands as held is resumed
    on its page."""
    with sessions.begin() as db:
        project = active_project(db, name, lock=True)
        budget = review_budget.locked_budget(db, project.id) if key == "review_tokens" else None
        found = one(db, project, key)
        value = wanted(found, to)
        limit = LIMITS[key]
        if budget is not None:
            budget.token_limit = int(value)
            required = budget.required
            if required is not None and int(value) - budget.used - budget.reserved >= required:
                budget.required = None
        else:
            row = db.scalar(select(ReviewSettings).where(ReviewSettings.project_id == project.id))
            if row is None:
                # Counted from the month's beginning, as the default it replaces was.
                row = ReviewSettings(project_id=project.id, dollars_from=None)
                db.add(row)
            if limit.number is None:
                row.dollar_limit = float(value)
            else:
                known = review_settings.NUMBERS[limit.number]
                own = dict(row.numbers or {})
                own[limit.number] = float(value)
                if float(value) == known.default:
                    own.pop(limit.number)
                row.numbers = own or None
        db.flush()
        review_settings.forget(project.id)
        after = one(db, project, key)
        return {
            "project": project.name,
            "limit": key,
            "was": found["set_to"],
            "now": after["set_to"],
            "unit": limit.unit,
            "still_holds": after["holds"],
        }
