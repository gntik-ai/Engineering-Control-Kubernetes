"""What is changed for one run while it runs.

A run starts from a version of its flow and follows it. An amendment changes what that one
run follows from its next step on: a setting of a task that is not under way, how many
rounds the run has, a task passed, a task put before another. The flow itself is not
touched, and other runs are not either.

Everything here is fixed and asks nothing: the amendments are applied to the document the
run started with, in the order they were made, and what comes of it is checked like a flow
that is saved. What holds for every flow cannot be amended away, by anyone: a change that
would let the run publish what no reader of the other subscription passed, what the tests
did not pass, what was not scanned for secrets, or without the administrator's decision,
is refused with the rule it breaks.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final

from engineering_control.engine import provide, stages, validate
from engineering_control.engine.catalogue import (
    BUDGETS,
    REPAIR_ROUNDS,
    REPAIR_ROUNDS_CEILING,
    TASKS,
)
from engineering_control.engine.document import NODE_ID, Document, Node
from engineering_control.sandbox.deliver import GRANTED_AT_MOST, ROUNDS_CEILING

# The kinds that change the document the run follows.
SET: Final = "set"
ROUNDS: Final = "rounds"
# How long the run may be under way in all, in minutes.
TIME: Final = "time"
SKIP: Final = "skip"
BEFORE: Final = "before"
# Once, when the step under way has ended, the run goes back to a task.
BACK: Final = "back"
# Rounds beyond the platform's ceiling, for this one run. The administrator's alone: the
# flow is not changed by it, and its reviews, tests and scans hold for every round.
GRANT: Final = "grant"
DOCUMENT_KINDS: Final = (SET, ROUNDS, TIME, SKIP, BEFORE)
PARAMETERS: Final = (SET, ROUNDS, TIME)
STRUCTURE: Final = (SKIP, BEFORE, BACK)
KINDS: Final = (*DOCUMENT_KINDS, BACK, GRANT)
# The settings of a task that can be changed for one run.
SETTINGS: Final = ("instruction", "models", "minutes")
# How many amendments one run may have.
AT_MOST: Final = 40
# Why commands somebody wrote wait for the administrator, whatever a project allows.


class Refused(ValueError):
    """The amendment cannot be made. ``rule`` names what it breaks."""

    def __init__(self, rule: str, text: str) -> None:
        super().__init__(text)
        self.rule = rule
        self.text = text


def _with(value: dict[str, Any]) -> dict[str, Any]:
    """The settings a task that is put in is given."""
    given = value.get("with")
    return dict(given) if isinstance(given, dict) else {}


def _lead(
    nodes: list[Node], start: str, away: str, to: str | None, but: str
) -> tuple[list[Node], str]:
    """Everything that led to ``away`` leads to ``to``, except from ``but`` itself."""
    led = [
        node
        if node.id == but
        else replace(
            node,
            next={
                outcome: (to if target == away else target) for outcome, target in node.next.items()
            },
        )
        for node in nodes
    ]
    return led, (to or "") if start == away else start


def _repairs(node: Node, rounds: int) -> Node:
    """The task that reads a failed check has a number of its own: how often the run repairs
    what is red on its pull request. A run that is given more rounds repairs as often too,
    or it fails again at once on the repairs it had (24 December: falcone #2282, granted
    five, ended twice on three). Fewer rounds take no repair away, and a flow that repairs
    nothing is left at that."""
    if node.task != "github.failed_check":
        return node
    has = node.params.get("rounds", REPAIR_ROUNDS)
    if isinstance(has, bool) or not isinstance(has, int) or has < 1:
        return node
    allowed = max(has, min(rounds, REPAIR_ROUNDS_CEILING))
    return node if allowed == has else replace(node, params={**node.params, "rounds": allowed})


def apply_one(document: Document, kind: str, step: str | None, value: dict[str, Any]) -> Document:
    """The document with one amendment made. Says what is wrong with the amendment
    itself; whether the flow that comes of it holds is :func:`broken`'s to say."""
    nodes = list(document.nodes)
    if kind == ROUNDS:
        rounds = value.get("rounds")
        limit = BUDGETS["rounds"]
        if isinstance(rounds, bool) or not isinstance(rounds, int):
            raise Refused("budget", "The rounds of a run are a whole number.")
        if not int(limit.low or 1) <= rounds <= int(limit.high or rounds):
            raise Refused(
                "budget", f"A run has between {limit.low} and {limit.high} rounds, like any flow."
            )
        return replace(
            document,
            budgets={**document.budgets, "rounds": rounds},
            nodes=type(document.nodes)(_repairs(node, rounds) for node in nodes),
        )
    if kind == TIME:
        minutes = value.get("minutes")
        limit = BUDGETS["minutes"]
        if isinstance(minutes, bool) or not isinstance(minutes, int):
            raise Refused("budget", "The time of a run is a whole number of minutes.")
        if not int(limit.low or 1) <= minutes <= int(limit.high or minutes):
            raise Refused(
                "budget", f"A run has between {limit.low} and {limit.high} minutes, like any flow."
            )
        return replace(document, budgets={**document.budgets, "minutes": minutes})
    node = document.node(str(step or ""))
    if node is None:
        raise Refused("task", f"The run's flow has no task {step}.")
    task = TASKS.get(node.task)
    if task is None:
        raise Refused("task", f"{node.id} is a task the platform no longer has.")
    if kind == SET:
        wrong = sorted(set(value) - set(SETTINGS))
        if wrong or not value:
            raise Refused(
                "setting",
                "For one run a task's instruction, its model and effort, and its minutes "
                "can be changed, and nothing else.",
            )
        has = {param.name for param in task.params}
        missing = sorted(set(value) - has)
        if missing:
            raise Refused("setting", f"{task.title} has no setting {missing[0]}.")
        changed = replace(node, params={**node.params, **value})
        return replace(document, nodes=tuple(changed if n.id == node.id else n for n in nodes))
    if kind == SKIP:
        if task.where == "control":
            raise Refused("task", f"{node.id} only chooses a way: it cannot be passed.")
        way = stages.expected(node.task)
        to = node.next.get(str(way)) if way else None
        if to == node.id:
            raise Refused("task", f"{node.id} leads back to itself: it cannot be passed.")
        led, start = _lead(nodes, document.start, node.id, to, node.id)
        if not start:
            raise Refused("start", f"Passing {node.id} would leave the run nothing to begin with.")
        return replace(document, nodes=tuple(led), start=start)
    if kind == BEFORE:
        new_id = str(value.get("id") or "")
        put = TASKS.get(str(value.get("task") or ""))
        if put is None or put.retired:
            raise Refused("task", f"There is no task {value.get('task')} to put there.")
        if put.where == "control":
            raise Refused("task", "A task that only chooses a way cannot be put in for one run.")
        if put.key == provide.TASK:
            try:
                provide.wanted(_with(value))
            except (provide.Unknown, ValueError) as unknown:
                raise Refused("setting", str(unknown)) from unknown
        if not NODE_ID.fullmatch(new_id) or document.node(new_id) is not None:
            raise Refused(
                "task", f"{new_id or 'The new task'} needs a name of its own in the flow."
            )
        given = value.get("with")
        settings: dict[str, Any] = dict(given) if isinstance(given, dict) else {}
        outcomes = [str(getattr(outcome, "key", outcome)) for outcome in put.outcomes]
        added = Node(
            id=new_id,
            task=put.key,
            params=settings,
            # However it ends, the task it was put before follows.
            next={outcome: node.id for outcome in outcomes},
        )
        led, start = _lead(nodes, document.start, node.id, new_id, new_id)
        at = next(index for index, found in enumerate(led) if found.id == node.id)
        led.insert(at, added)
        return replace(document, nodes=tuple(led), start=start)
    raise Refused("kind", f"There is no amendment of the kind {kind}.")


def apply(document: Document, amendments: list[dict[str, Any]]) -> Document:
    """The document with every amendment made, in the order they were made."""
    for amendment in amendments:
        if amendment.get("kind") in DOCUMENT_KINDS:
            document = apply_one(
                document,
                str(amendment["kind"]),
                amendment.get("step"),
                dict(amendment.get("value") or {}),
            )
    return document


def granted(value: dict[str, Any], *, by: str, allowed: int, had: int) -> int:
    """How many rounds beyond the ceiling a run has with one grant more. ``allowed`` is
    how many rounds it has now, ``had`` how many of them were granted before."""
    more = value.get("more")
    if by != "administrator":
        raise Refused("grant", "Rounds beyond the ceiling are the administrator's to grant.")
    if isinstance(more, bool) or not isinstance(more, int) or more < 1:
        raise Refused("grant", "The rounds granted are a whole number, one or more.")
    if allowed - had < ROUNDS_CEILING:
        raise Refused(
            "grant",
            f"The run has {allowed} rounds and can have {ROUNDS_CEILING} without a grant: "
            "raise its rounds first.",
        )
    if had + more > GRANTED_AT_MOST:
        raise Refused(
            "grant",
            f"A run is granted at most {GRANTED_AT_MOST} rounds beyond the ceiling, and it "
            f"was granted {had} already.",
        )
    return had + more


def broken(before: Document, after: Document) -> list[dict[str, Any]]:
    """What is wrong with the flow after the amendments that was not wrong before them:
    the rules of every flow that the amendments would break."""
    had = {
        (problem["rule"], problem["where"], problem["text"]) for problem in validate.errors(before)
    }
    return [
        problem
        for problem in validate.errors(after)
        if (problem["rule"], problem["where"], problem["text"]) not in had
    ]


def check(before: Document, after: Document) -> None:
    """Refuse what breaks a rule of every flow, naming the first rule broken."""
    wrong = broken(before, after)
    if wrong:
        first = wrong[0]
        raise Refused(str(first["rule"]), str(first["text"]))


def back_to(document: Document, step: str | None) -> Node:
    """The task a run is sent back to: one of its flow that runs as a step of its own."""
    node = document.node(str(step or ""))
    if node is None:
        raise Refused("task", f"The run's flow has no task {step}.")
    task = TASKS.get(node.task)
    if task is None or task.where in ("control", "platform"):
        raise Refused(
            "task",
            f"{node.id} is not a task that runs as a step: a run is sent back to one that is.",
        )
    return node


def reached(document: Document, standing: set[str]) -> set[str]:
    """The tasks a run can still come to from where it stands: what follows the tasks
    named, by any of their outcomes, as far as the flow leads."""
    found: set[str] = set()
    todo = [name for name in standing if name]
    while todo:
        node = document.node(todo.pop())
        for target in node.next.values() if node is not None else ():
            if target and target not in found:
                found.add(str(target))
                todo.append(str(target))
    return found


_EFFORTS: Final = ("default", "low", "medium", "high", "xhigh", "max")


def beyond(
    started: Document, current: Document, kind: str, step: str | None, value: dict[str, Any]
) -> str | None:
    """Why an amendment goes beyond what the supervisor changes by itself, when it does:
    which steps a run takes, more minutes or rounds than its flow gives, a model other
    than the flow's or one that reasons harder. None: it stays within the flow."""
    if kind == BEFORE and value.get("task") == provide.TASK:
        # What a run's sandbox is given is the supervisor's to decide, the names of the
        # platform's list and commands of its own writing alike: the image is not
        # changed, the sandbox reaches the hosts of the proxy's list and nothing else,
        # and what a project keeps is seen and taken away on its page.
        return None
    if kind in STRUCTURE:
        return "Which steps a run takes is yours to say."
    if kind == ROUNDS:
        allowed = BUDGETS["rounds"].default
        has = started.budgets.get("rounds", allowed)
        if int(value.get("rounds") or 0) > int(has or 0):
            return "More rounds than the run's flow gives it."
        return None
    if kind == TIME:
        has = started.budgets.get("minutes", BUDGETS["minutes"].default)
        if int(value.get("minutes") or 0) > int(has or 0):
            return "More time than the run's flow gives it."
        return None
    node = started.node(str(step or "")) or current.node(str(step or ""))
    task = TASKS.get(node.task) if node is not None else None
    if node is None or task is None:
        return None
    defaults = task.defaults()
    if "minutes" in value:
        gives = node.params.get("minutes", defaults.get("minutes"))
        if isinstance(gives, int) and int(value.get("minutes") or 0) > gives:
            return "More minutes than the flow gives this task."
    if "models" in value:
        has = node.params.get("models") or {}
        wanted = value.get("models") or {}
        for provider, chosen in wanted.items() if isinstance(wanted, dict) else ():
            was = has.get(provider) if isinstance(has, dict) else None
            was = was if isinstance(was, dict) else {}
            chosen = chosen if isinstance(chosen, dict) else {}
            if chosen == was:
                continue
            if chosen.get("model") != was.get("model"):
                return "A model other than the one the flow gives this task."
            effort, before = (
                str(chosen.get("effort") or "default"),
                str(was.get("effort") or "default"),
            )
            if effort not in _EFFORTS or before not in _EFFORTS:
                return "An effort other than the one the flow gives this task."
            if _EFFORTS.index(effort) > _EFFORTS.index(before):
                return "A model that reasons harder than the flow has it."
    return None


def words(kind: str, step: str | None, value: dict[str, Any]) -> str:
    """The amendment in a sentence, for the run's page and its record."""
    if kind == ROUNDS:
        return f"The run has {value.get('rounds')} rounds."
    if kind == GRANT:
        more = value.get("more")
        return f"The run is granted {more} round{'' if more == 1 else 's'} beyond the ceiling."
    if kind == TIME:
        return f"The run may take {value.get('minutes')} minutes in all."
    if kind == SKIP:
        return f"{step} is passed."
    if kind == BACK:
        return f"The run goes back to {step} when the step under way has ended."
    if kind == BEFORE and value.get("task") == provide.TASK:
        try:
            names = provide.titles(provide.wanted(dict(value.get("with") or {})))
        except (provide.Unknown, ValueError):
            names = "something"
        return f"{names} is added to the sandbox before {step}."
    if kind == BEFORE:
        return f"{value.get('id')} ({value.get('task')}) is put before {step}."
    said = []
    if "instruction" in value:
        said.append("its instruction")
    if "models" in value:
        said.append("its model and effort")
    if "minutes" in value:
        said.append(f"its minutes ({value.get('minutes')})")
    return f"{step}: {', '.join(said) or 'a setting'} changed."
