"""Where a run stands, read from its flow: which task a step is, which of the four stages
of a fix that task belongs to, and which answer a task is expected to give.

Fixed, and no model is asked. The supervisor that follows a run is given a turn at the end
of each stage and at an answer that is not the expected one; what counts as either is said
here, in one place.

The stages are the ones the bug's flow is built in: A, whether the bug shows (the staging
environment); B, the fix made and checked (the plan, the maker, the reader, the tests); C,
the pull request and GitHub's checks; D, the deployment and the last check. Cloning and
checking out belong to none: a run does them again when it repairs a red check, and that
is no new stage.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from engineering_control.engine import parts
from engineering_control.engine.builtin import BUILTIN, FLOW_OF_KIND
from engineering_control.engine.catalogue import TASKS
from engineering_control.engine.document import Document, FlowInvalid, parse

STAGES: Final = {
    "A": "whether the bug shows",
    "B": "the fix, made and checked",
    "C": "the pull request and its checks",
    "D": "the deployment and the last check",
}

_STAGE_OF_TASK: Final = {
    "staging.version": "A",
    "staging.reproduce": "A",
    "people.approval": "C",
    "deploy.argocd": "D",
    "staging.recheck": "D",
    "staging.result": "D",
}
_STAGE_OF_GROUP: Final = (
    ("github.", "C"),
    ("fix.", "B"),
    ("agent.", "B"),
    ("code.", "B"),
    ("model.", "B"),
    ("check.", "B"),
    ("change.", "B"),
)

# Answers that send a run round its loop: a round is used, which is counted, and is a
# moment only when the run uses more rounds than runs of its flow do.
ROUNDS: Final = frozenset(
    {
        ("agent.review", "changes"),
        ("agent.check", "changes"),
        ("fix.review", "changes"),
        ("fix.third", "changes"),
        ("fix.plan_check", "rejected"),
        ("model.judge", "changes"),
        ("check.tests", "failed"),
        ("code.tests", "failed"),
        ("code.run", "failed"),
        ("code.apply", "refused"),
    }
)
# Tasks whose answers are all ways the flow goes on: none of them is the unexpected one.
ROUTINE: Final = frozenset(
    {
        "model.choose",
        "model.edit",
        "model.summarise",
        "control.when",
        "control.each",
        "control.part",
        # The administrator's own answer.
        "people.approval",
        "github.rerun",
        "code.find",
        "code.suspects",
        "code.digest",
        "agent.plan_areas",
        "agent.audit",
        "agent.audit_application",
        "agent.discover",
    }
)

Documents = Callable[[str, int], Document | None]


def stage_of(task: str | None) -> str | None:
    """The stage a task belongs to, or None for one that belongs to none (a task that
    only decides where the flow goes on, the records an audit leaves)."""
    if not task:
        return None
    if task in _STAGE_OF_TASK:
        return _STAGE_OF_TASK[task]
    for prefix, stage in _STAGE_OF_GROUP:
        if task.startswith(prefix):
            return stage
    return None


def expected(task: str | None) -> str | None:
    """The answer a task gives when all is well: the first its type names."""
    found = TASKS.get(str(task or ""))
    if found is None or not found.outcomes:
        return None
    first = found.outcomes[0]
    return str(getattr(first, "key", first))


def unexpected(task: str | None, outcome: str | None) -> bool:
    """Whether a task that ended without failing gave an answer other than the expected
    one, and not one that only sends the run round its loop."""
    if not task or not outcome or task in ROUTINE or (task, outcome) in ROUNDS:
        return False
    wanted = expected(task)
    return wanted is not None and outcome != wanted


def round_used(task: str | None, outcome: str | None) -> bool:
    return (str(task or ""), str(outcome or "")) in ROUNDS


def flow_document(
    run_kind: str, run_data: dict[str, Any], documents: Documents | None
) -> Document | None:
    """The flow a run follows, at the version it started with and with its parts in
    place. None when it cannot be read: who only watches a run does not stop for that."""
    flow = run_data.get("flow") or {}
    carried = run_data.get("flow_document")
    try:
        if carried:
            return parse(carried)
        key = str(flow.get("key") or FLOW_OF_KIND.get(run_kind) or "")
        version = int(flow.get("version") or 0)
        found = documents(key, version) if version and documents is not None else None
        if found is None:
            found = BUILTIN.get(key)
        if found is None:
            return None
        pinned = flow.get("parts") if isinstance(flow.get("parts"), dict) else None
        expanded, wrong, _origin = parts.expand(found, pinned=pinned)
        return None if wrong else expanded
    except (FlowInvalid, ValueError, TypeError):
        return None


def task_of(document: Document | None, name: str | None) -> str | None:
    """The type of the task a step of that name carries out."""
    if document is None or not name:
        return None
    node = document.node(str(name))
    return node.task if node is not None and node.task in TASKS else None


# Where a run stands among the platform's own tasks, by what the run says of itself: these
# are no steps, so the stage is read from the word the task leaves.
STAGE_OF_OUTCOME: Final = {
    "published": "C",
    "checking": "C",
    "checks_passed": "C",
    "checks_failed": "C",
    "checks_unreadable": "C",
    "check_read": "C",
    "rerun": "C",
    "pushed": "C",
    "push_failed": "C",
    "conflicts": "C",
    "behind": "C",
    "up_to_date": "C",
    "publish_failed": "C",
    "merged": "C",
    "not_merged": "C",
    "merge_refused": "C",
    "merged_outside": "C",
    "moved": "C",
    "not_in_order": "C",
    "closed": "C",
    "left_open": "C",
    "deploying": "D",
    "deployed": "D",
    "not_deployed": "D",
    "unhealthy": "D",
    "verified": "D",
    "still_shows": "D",
    "unconfirmed": "D",
    "not_checked": "D",
    "issue_untold": "D",
}
# The ones of them that say a task of the platform's own did not go as hoped.
NOT_AS_HOPED: Final = frozenset(
    {
        "checks_failed",
        "checks_unreadable",
        "push_failed",
        "publish_failed",
        # The run brings it up to date where its flow says so; it is still not what
        # was hoped for.
        "conflicts",
        "not_merged",
        "merge_refused",
        # Somebody merged the pull request on GitHub, or it holds commits of theirs, or
        # a person asked for changes: the platform did not bring it to its end itself.
        "merged_outside",
        "moved",
        "not_in_order",
        "not_deployed",
        "unhealthy",
        "still_shows",
        "unconfirmed",
        "not_checked",
        "issue_untold",
    }
)
