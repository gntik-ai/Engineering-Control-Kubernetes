"""The processes the supervisor keeps to, written as records.

A process is steps in order. Each step says who takes it, what has to be there before it
and what it leaves behind. The records are what a tool reads to refuse a step that is
taken out of turn, and what the console shows when it says how work is done here: the
supervisor's prompt describes them, and does not define them.

A step that is not built yet says so. It is part of the process as it was decided, and
no tool acts on it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

# Who takes a step.
SUPERVISOR: Final = "supervisor"
PLATFORM: Final = "platform"
ADMINISTRATOR: Final = "administrator"
FLOW: Final = "flow"


@dataclass(frozen=True)
class Step:
    key: str
    name: str
    by: str
    # What has to be there before the step, and what it leaves, as facts by name.
    needs: tuple[str, ...]
    leaves: tuple[str, ...]
    about: str
    built: bool = True


@dataclass(frozen=True)
class Process:
    key: str
    name: str
    about: str
    steps: tuple[Step, ...]

    def step(self, key: str) -> Step:
        return next(step for step in self.steps if step.key == key)

    def missing(self, key: str, facts: set[str]) -> tuple[str, ...]:
        """What a step needs that is not there: with nothing missing it may be taken."""
        return tuple(need for need in self.step(key).needs if need not in facts)


MAKE_QUEUE: Final = Process(
    "make-queue",
    "Make a queue",
    "From a request in words to a queue of one type of work, in an order with reasons. "
    "A request that covers bugs and enhancements makes one queue of each.",
    (
        Step(
            "select",
            "Find the issues the request is about",
            SUPERVISOR,
            ("request", "project"),
            ("issues",),
            "Open issues of the one project, read from the backlog and not from memory.",
        ),
        Step(
            "type",
            "Say what type each issue is",
            PLATFORM,
            ("issues",),
            ("types",),
            "A tag decides: the administrator's word, the type on GitHub, a label, the "
            "title. Then the plan: an issue under a User Story that no tag calls a bug is "
            "an enhancement. Where neither says, a decision model and the project's judge "
            "are asked; what they do not agree on waits for the administrator and is left "
            "out.",
        ),
        Step(
            "admit",
            "Leave out what may not be worked on",
            PLATFORM,
            ("issues", "types"),
            ("admitted",),
            "An issue that is closed, of no type, in another queue under way, awaiting "
            "approval, or work on a service that is being replaced is left out, each with "
            "the reason.",
        ),
        Step(
            "order",
            "Order the issues of each type",
            SUPERVISOR,
            ("admitted",),
            ("order",),
            "What depends on what, risk and priority; for bugs, the most severe first. "
            "Every place has its reason.",
        ),
        Step(
            "make",
            "Make the queue",
            SUPERVISOR,
            ("admitted", "order"),
            ("queue",),
            "One queue a type, as a draft: nothing runs by making it.",
        ),
        Step(
            "start",
            "Start the queue",
            ADMINISTRATOR,
            ("queue",),
            ("running",),
            "The administrator's word, or the supervisor's within the budgets where the "
            "project's settings allow it.",
        ),
    ),
)

FIX_BUG: Final = Process(
    "fix-bug",
    "Fix a bug",
    "From a bug in a queue to a fix that staging confirms. The supervisor is told at the "
    "end of every stage and whenever a run does not look as runs of this flow do.",
    (
        Step(
            "reproduce",
            "Show the bug on staging",
            FLOW,
            ("bug", "staging"),
            ("shown", "script"),
            "In the version installed on staging: it shows, it does not, or it cannot be "
            "told. What does not show there and at the head of the default branch ends "
            "here as “Cannot reproduce”.",
        ),
        Step(
            "test",
            "Write a test that fails because of the bug",
            FLOW,
            ("bug",),
            ("failing_test",),
            "A test of its own in the repository, seen to fail for the bug's reason.",
        ),
        Step(
            "fix",
            "Fix it",
            FLOW,
            ("failing_test",),
            ("change",),
            "The maker removes the cause. The test passes and what passed before still does.",
        ),
        Step(
            "check",
            "Check the fix",
            FLOW,
            ("change",),
            ("approved_change",),
            "A checker of the other maker reads the whole change. The project's tests "
            "are compared with before the change, and it is scanned for secrets.",
        ),
        Step(
            "publish",
            "Open the pull request",
            PLATFORM,
            ("approved_change",),
            ("pull_request",),
            "At the checker's approval where the project's settings say so, and on the "
            "administrator's word otherwise.",
        ),
        Step(
            "checks",
            "Follow GitHub's checks, and repair what is red",
            FLOW,
            ("pull_request",),
            ("green",),
            "Red is read and repaired, also where it is not the change's, until the "
            "checks are green or the rounds are used up.",
        ),
        Step(
            "merge",
            "Merge",
            PLATFORM,
            ("green",),
            ("merged",),
            "By the platform, and only what is green at that moment: the checks are read "
            "again right before it. On the administrator's word instead where the "
            "project is set to ask, and where something is not in order: nothing checked "
            "it, a person asked for changes on GitHub, a draft, a conflict. Never by hand "
            "on GitHub; one merged there all the same is seen, and said.",
        ),
        Step(
            "deploy",
            "Deployed on staging",
            PLATFORM,
            ("merged", "staging"),
            ("deployed",),
            "Through Argo CD: synced to a revision that holds the merge, and healthy.",
        ),
        Step(
            "confirm",
            "The bug no longer shows",
            PLATFORM,
            ("deployed", "script"),
            ("verified",),
            "The script that showed it is run again. It passes: the bug is fixed and "
            "verified and its issue is closed. It fails: the bug is in progress again.",
        ),
    ),
)

PROCESSES: Final = {process.key: process for process in (MAKE_QUEUE, FIX_BUG)}


def shown() -> list[dict[str, Any]]:
    """The processes as the console and the supervisor's tools read them."""
    return [
        {
            "key": process.key,
            "name": process.name,
            "about": process.about,
            "steps": [
                {
                    "key": step.key,
                    "name": step.name,
                    "by": step.by,
                    "needs": list(step.needs),
                    "leaves": list(step.leaves),
                    "about": step.about,
                    "built": step.built,
                }
                for step in process.steps
            ],
        }
        for process in PROCESSES.values()
    ]


def check() -> list[str]:
    """What is wrong with the records themselves: a step that needs a fact no earlier
    step leaves and that is not given from outside, or two steps of one name."""
    given = {"request", "project", "bug", "staging"}
    problems = []
    for process in PROCESSES.values():
        there = set(given)
        seen: set[str] = set()
        for step in process.steps:
            if step.key in seen:
                problems.append(f"{process.key}: two steps are called {step.key}")
            seen.add(step.key)
            for need in step.needs:
                if need not in there:
                    problems.append(f"{process.key}/{step.key}: nothing leaves {need}")
            there |= set(step.leaves)
    return problems
