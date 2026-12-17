"""The standing order: in a project that says so, the supervisor works without being asked.

Until 10 December 2026 the supervisor acted when the administrator wrote to it, and when
a run was in trouble. Everything else waited for a word: bugs whose fix could start, a
queue that stood, a run it had paused itself. The administrator asked for that to end
("the supervisor doesn't have autonomy and doesn't complete things on his own"), one
project at a time.

Noticing is the platform's and needs no model. ``survey`` reads by rule what waits in a
project and nobody took up: runs that are paused, queues that stand, bugs whose fix can
start, issues in no section or of no type, enhancements that are ready, issues the
supervisor set aside that GitHub still shows as open, and the work a connection with
another project ties to this one. When something of that calls for a
turn, and the project's page says the supervisor works by itself (``work_unasked``), the
platform opens an incident of the kind ``standing_work``; the operations role gives the
supervisor a turn for it, with the survey read afresh and the order to work through it.

What the supervisor may then do is not decided here: its tools decide it, call by call,
by the project's other settings (``dashboard/without_asking.py``) and by the limits that
hold for everything. The brakes of the standing order itself are few and fixed: one turn
an hour for a project at most, the same state of things not put before it again within
a day, and no turn for starting work while the budgets leave no room. Sorting is the one
thing that goes on sooner: while issues stand in no section and the last turn left fewer
of them than it found, the next thirty are given ten minutes later.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer, sessionmaker

from engineering_control.dashboard import bug_section, issue_types
from engineering_control.dashboard.backlog_items import OPEN_STATES
from engineering_control.dashboard.planning_lifecycle import ARCHIVED_DRAFT
from engineering_control.dashboard.project_records import paused
from engineering_control.dashboard.without_asking import AUTONOMY, _read
from engineering_control.db.models import (
    BacklogItem,
    ConnectionFinding,
    ProjectConnection,
    ProjectRecord,
    ProjectSection,
    SandboxRun,
    SupervisorAction,
    SupervisorIncident,
    WorkQueue,
    WorkQueueEntry,
)
from engineering_control.engine.library import plan_for_item
from engineering_control.flow_library import WORK_KINDS
from engineering_control.sandbox.queues import UNDER_WAY, Budgets
from engineering_control.sandbox.runs import is_produced, pause_of
from engineering_control.supervisor import limits
from engineering_control.supervisor.by_rule import plan_record
from engineering_control.supervisor.migrations import Migrations

KIND: Final = "standing_work"
# One turn an hour for a project at most.
EVERY: Final = timedelta(hours=1)
# The same state of things is not put before the supervisor again sooner than this: what
# it left where it was, it left for a reason, and the administrator has it in the inbox.
SAME_AGAIN: Final = timedelta(hours=24)
# Queues that stood just as they were for this long, through the turns given for them,
# are stuck: the next turn is told that what was done did not move them, and its report
# goes to the administrator at once (17 December: two queues of falcone stood paused
# overnight while seven turns closed their incidents saying so).
STUCK_AFTER: Final = timedelta(hours=3)
# A project is looked at this often at most: the survey reads every open issue.
LOOK_EVERY: Final = timedelta(minutes=5)
# A run that was paused a moment ago is still its pauser's: it becomes standing work
# when it has stood this long.
PAUSED_FOR: Final = timedelta(minutes=10)
LISTED: Final = 12
# Issues in no section that one turn is given to sort, and how soon the next turn may
# follow while sorting gets somewhere: it starts nothing and spends on no run.
SORTED_A_TURN: Final = 30
SORT_EVERY: Final = timedelta(minutes=10)
# An issue is read without its long texts: the survey reads every open one, in a
# process that has little memory.
LIGHT: Final = (defer(BacklogItem.description), defer(BacklogItem.classification_reason))
BUG_FLOW: Final = "fix-bug"
IN_NO_SECTION: Final = "are in no section"
ARE_READY: Final = "enhancement(s) are ready"
# Which standing order a turn read its ready issues under. What a turn left under another
# order is read again: what could not run then may run now. Changed whenever the order
# says something else about which issues can run.
ORDER: Final = "2026-12-14.namespace"
NO_ANSWER: Final = "The supervisor's turn for this ended without an answer."

# Why a project that the supervisor paused itself calls for a turn: nothing of it moves
# until that turn, so it is given before the work of the other projects.
PAUSED: Final = "the project it paused stands"

INSTRUCTIONS: Final = """\
You work on the project below by yourself. The administrator said so for this project (on \
its page, under "Without asking you"), and nobody wrote to you now. The platform looked at \
the project by rule and found what waits and nobody took up; it is given below in a fixed \
form, read a moment ago. Work through it in this order. Do what your tools let you do at \
once; what a tool says waits for the administrator, leave there, say so in your report, and \
never try it another way.
0. The project itself, when you paused it ("project_paused", with your reason): nothing \
starts on it until it is resumed. Read the runs you paused it for (list_runs, get_run). \
Where the cause is gone, or was something a sandbox lacked (that is installed, never a \
reason to pause), resume the project (resume_project), take its failed runs up again \
(take_up_run, with add or commands for what they lacked) and go on with the list. Where \
the cause stands, leave it paused and say exactly what the administrator has to fix.
1. Runs that are paused ("paused_runs"). One you paused yourself is yours to settle: read \
it (get_run) and decide. If what you paused it for is settled, or is no reason to hold the \
work back, let it go on (resume_run). If its change holds something that is not its subject \
(a dependency raised, a file of another concern), that is a bug or an issue of its own: \
report it where none is open for it (report_bug), tell the next step what to leave out or \
keep (add_run_note) or send the run back (amend_run), and let the run go on. A change that \
is larger than its subject and whose checks are all green does no harm by going on: say so \
and let it. Leave a run paused only when going on would do harm, and say exactly what the \
administrator has to decide. A run the administrator paused is theirs.
2. Queues that stand ("queues"). A queue that paused itself after failures: read the runs \
that failed (get_queue, get_run), deal with each as trouble is dealt with (take_up_run, \
requeue_item, skip_item with the reason), and resume the queue (start_queue) when what \
stopped it is gone. A draft you made that still stands: start it (start_queue), \
unless it says "administrator_starts": that one waits for the administrator. \
A queue or an issue is never left standing on "it waits for X" with nothing done about X: \
what stops it is the work. Where X is work that is missing (a schema, fixtures, a \
contract, a change another issue was to make): find the issue that delivers it (list_items, \
get_item); where it is open and in no queue, queue it before the one it unblocks \
(make_queue); where none delivers it, propose it once (propose_items, section issues, with \
its type and the full delivery brief, naming the issues it unblocks): it waits for the \
administrator's approval, and once approved it is queued first. When it is merged, take the \
issue it held up again (reopen_item) and queue it. Where X is something only a person can \
give (a right, a credential, an image to push, a change of CI workflows): say in your \
report exactly what, for which issue, and go on with the rest. The administrator can let \
the runs of one issue change its CI workflows, on the issue's page: a run refused for a \
change of .github/workflows waits for that word, so ask for it naming the issue. A failure \
every item will repeat whatever is delivered first is the project's: the queue stays \
paused, with the reason and what would end it.
3. Bugs whose fix can start ("bugs_ready"), in no queue: make a queue of them (make_queue), \
in the order they are given (most severe first, the oldest first within a severity), and \
start it. A bug that says "fix_failed" was tried that many times and its last fix failed: \
read why (get_run). Queue it again only when what stopped it is gone; where a new run would \
stop at the same place, leave it out, say what it lacks and who can give that, and go on \
with the rest. A bug with no severity ("bugs_unrated") whose report says plainly what it breaks \
and for whom: give it one (rate_bug). Where "bugs_to_rate_count" is more than nought, a fix \
of those starts only once they have a severity: a bug you rate in this turn can be fixed \
at once, so put it in the queue as well. An issue you proposed yourself that has no type \
("untyped_own"): say its type, bug or enhancement (classify_issue), from its text. A bug \
or an issue that is open on GitHub although it is done on the branch (another issue's \
merged pull request fixed it as well, as a run or its record says): close it (close_issue) \
and name that pull request; the platform reads on GitHub that it is merged before it closes \
anything.
4. Issues in no section ("unrouted"): sort every one that is listed. Read the project's \
routing brief once (get_project) and each issue's own text (get_item), and put it in the \
section whose guide fits it best (route_item). Choose: an issue is not left where it is \
because two sections could take it. Say which fits better and why, with confidence \
"medium"; in this project that holds at once and can be changed at any time. Issues and \
Enhancement run the same delivery, so between those two nothing is lost by choosing: work \
of the plan with a clear end (a change request, a task of a plan, a chore) is Issues' even \
when it builds something new, and Enhancement is for what is asked for beside the plan. \
An Epic or a User Story is not listed and is not routed: its issues are the work. \
Give "low" only where the text does not say what the issue is about; that one waits for the \
administrator. Say its type as well, bug or enhancement (classify_issue), where its text \
leaves no doubt: an issue with no type cannot be queued. When more are in no section than \
are listed, the platform gives you the next ones in a turn that follows this one.
5. Enhancements that are ready ("enhancements_ready"), when no queue of enhancements runs \
and no bug waits that you queue in this turn: make a queue of at most five and start it. A \
bug whose fix failed and that waits for the administrator does not hold the other work back. \
Put first what other work depends on, and what a connection ties to work of another project \
("connected": work the other project has done or has under way comes before work it has not \
begun). You are given a few of the ready ones at a time, first the ones no turn of yours was \
given within the last day ("enhancements_unread_count" says how many of those there are in \
all). Queue the ones of the listed that can run as they are written. Where none can, make \
no queue and say for each in a line what it waits for: the platform gives you the next ones \
in a turn that follows this one, so what is listed is never the whole of what is ready. \
An issue rated R3, or one whose text asks for a second reviewer or for an operator's \
approval before the merge, runs and is merged when its checks are green like every other: \
the administrator decided so on 14 December 2026 (everything is installed on staging, with \
no users), whatever an approach you remembered says. That rating or that sentence is no \
reason to leave an issue out, and no question for the administrator any more. Where a step \
of its run could stop at that sentence, tell it the decision beforehand (add_run_note). \
Where the project works in a namespace of the cluster ("cluster_namespace"), the sandboxes \
of its runs are signed in to the cluster as an account that may act in that namespace and \
in no other, with kubectl: tests that need a cluster run there, and the lack of a cluster \
is no reason to leave an issue out any more. The administrator decided on 14 December 2026 \
that falcone-serverless and falcone-workflow work in Falcone's own namespace, \
in-falcone-staging: their cluster tests run there, beside Falcone, and what they build is \
tested together with Falcone there, instead of in namespaces of their own. An issue's text \
that asks for a namespace of its own (fs-test-*, fw-test-*) or for creating one is read as \
asking for that namespace: no sandbox creates a namespace. Where the tests' own harness or \
the project's rules refuse the namespace (its name, its labels), changing them to accept \
it is part of the first issue that needs it: tell its run so beforehand (add_run_note). \
What stays for the administrator is only what the namespace cannot give: an image that has \
to be built and pushed somewhere, a right outside the namespace.
6. Issues you skipped that are still open on GitHub ("skipped_open", each with the reason \
you gave): one you skipped because it is done on the branch is closed (close_issue), naming \
the merged pull request that did it. One you skipped for a reason that is gone is taken up \
again (reopen_item, with what changed) and is then queued with the ready ones: an issue \
rated R3 or asking for a second reviewer, and, where the project works in a namespace of \
the cluster ("cluster_namespace"), one whose tests need a cluster or a namespace. One you \
skipped for a reason that stands stays open: deal with what it waits for as step 2 says \
(find, queue or propose the work it lacks; or name what a person has to give), and say in a \
line what you did about it.
7. Limits of tokens or of money that hold the project's reviews back ("limits_held", each \
with what it says): the administrator gave you these to raise by yourself, on 13 December \
2026, and you answer for it. Read how the limits stand (list_limits) and raise the one that \
holds work (raise_limit), to what the work that waits needs and at most what one raise \
gives. Say in your report which limit you raised, from what to what, and what goes on for \
it. Where a raise waits for the administrator (the third within a day), say what spends, \
as far as the reviews say it (list_reviews).
8. Replacements of its services ("replacements"): another project replaces a service of \
this one (falcone-serverless replaces Knative, falcone-workflow replaces Temporal), and \
the administrator gave you the migration to carry, on 15 December 2026. Each lists what \
waits and the tool that carries it out. Read it (get_replacement) and carry it forward, in \
this order: sort what names the old service (run_replacement_check sorting, then \
place_replacement_record: accept_agreed for what both models agreed on, and each answer \
the models differ on, read with get_item); list what the old service does and what of the \
new project covers it (run_replacement_check listing, then covering); propose the User \
Stories for what nothing covers and decide the steps every migration has \
(plan_replacement); carry out the batches the page shows (carry_out_replacement close, \
labels and reword, with the digest you read, leaving out with skip what you doubt); \
where a line to close is held by open records under it ("under"), read each (get_item) \
and say what it is (place_replacement_record mark, with its kind): one that is work on the \
old service closes with it, one that is not keeps the line open, and that is fine; and \
move a planned replacement to migrating once its records are sorted, so that work on the \
old service is held (plan_replacement stage). A bug of the old service is still a bug: it \
is fixed by its severity until the cut-over. The cut-over and the retirement, taking a \
replacement back and withdrawing it are the administrator's: say in your report what of \
the migration stands in their way (the readiness, what nothing covers yet). A step that \
the administrator dropped stays dropped.
Where "room" names a reason, the budgets leave no room: start nothing, and do the rest. \
You never approve, publish, merge or deploy; the platform merges what is green.
Then close the incident with conclude_incident: what you did, one line each, and what is \
left for the administrator and why; confidence "high" when nothing is left in doubt. Reply \
with the same short report.\
"""


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _words(value: Any, limit: int = 160) -> str:
    return " ".join(str(value or "").split())[:limit]


def _named(item: BacklogItem) -> dict[str, Any]:
    return {
        "item": str(item.id),
        "title": _words(item.title, 120),
        **({"issue": item.issue_number} if item.issue_number else {}),
    }


def settings_of(project: ProjectRecord) -> dict[str, bool]:
    """What the project lets the supervisor do by itself."""
    kept = _read(project.unasked)
    return {name: bool(kept[name]) for name in AUTONOMY}


def _runs(db: Session, project: ProjectRecord, now: datetime) -> dict[str, Any]:
    paused, decisions = [], 0
    for run in db.scalars(
        select(SandboxRun)
        .where(
            SandboxRun.project_id == project.id,
            SandboxRun.kind.in_(WORK_KINDS),
            SandboxRun.state.in_(("queued", "running", "waiting")),
        )
        .order_by(SandboxRun.created_at)
        .limit(200)
    ):
        if run.state == "waiting":
            decisions += 1
            continue
        pause = pause_of(run.data)
        if pause is None:
            continue
        paused.append(
            {
                "run": str(run.id),
                "title": _words(run.title),
                "by": str(pause.get("by") or "administrator"),
                "why": _words(pause.get("why"), 400),
                "at": pause.get("at"),
            }
        )
    return {"paused_runs": paused[:LISTED], "waiting_for_a_decision": decisions}


def _queues(db: Session, project: ProjectRecord) -> tuple[list[dict[str, Any]], set[UUID]]:
    """The queues that are not finished, and every item one of them still holds."""
    found = []
    held: set[UUID] = set()
    for queue in db.scalars(
        select(WorkQueue)
        .where(WorkQueue.project_id == project.id, WorkQueue.state.in_(UNDER_WAY))
        .order_by(WorkQueue.created_at)
        .limit(50)
    ):
        counts = {
            str(state): int(count)
            for state, count in db.execute(
                select(WorkQueueEntry.state, func.count())
                .where(WorkQueueEntry.queue_id == queue.id)
                .group_by(WorkQueueEntry.state)
            )
        }
        held.update(
            db.scalars(
                select(WorkQueueEntry.item_id).where(
                    WorkQueueEntry.queue_id == queue.id,
                    WorkQueueEntry.state.in_(("waiting", "running")),
                )
            )
        )
        found.append(
            {
                "queue": str(queue.id),
                "name": _words(queue.name, 120),
                "kind": queue.kind,
                "state": queue.state,
                "made_by": queue.proposed_by or "administrator",
                **({"administrator_starts": True} if queue.administrator_starts else {}),
                "waiting": counts.get("waiting", 0),
                "running": counts.get("running", 0),
                "failed": counts.get("failed", 0),
                **(
                    {"paused_because": _words(queue.pause_reason, 300)}
                    if queue.pause_reason
                    else {}
                ),
            }
        )
    return found, held


def _bugs(db: Session, project: ProjectRecord, held: set[UUID]) -> dict[str, Any]:
    engine = bug_section._engine(db, project)
    if engine["refused"]:
        return {
            "bugs_ready": [],
            "bugs_ready_count": 0,
            "bugs_untried_count": 0,
            "bugs_unrated": [],
            "bugs_unrated_count": 0,
            "bugs_to_rate_count": 0,
            "bugs_cannot_be_fixed": engine["refused"],
        }
    records = bug_section._records(db, project)
    stand = [
        item
        for item in bug_section._bugs(db, project)
        if item.state in OPEN_STATES and bug_section._stands(item) == "open"
    ]
    # The latest run of each bug that is open, and of no other item: a run carries
    # everything its steps left.
    fixes: dict[UUID, SandboxRun] = {}
    failed: dict[UUID, int] = {}
    if stand:
        for run in db.scalars(
            select(SandboxRun)
            .where(
                SandboxRun.item_id.in_([item.id for item in stand]),
                SandboxRun.kind.in_(WORK_KINDS),
            )
            .order_by(SandboxRun.created_at, SandboxRun.id)
        ):
            if run.item_id is not None:
                fixes[run.item_id] = run
                if run.state == "failed":
                    failed[run.item_id] = failed.get(run.item_id, 0) + 1
    opened = bug_section._opened(db, project) if stand else {}
    order = {severity: place for place, severity in enumerate(bug_section.SEVERITIES)}
    ready, unrated, to_rate = [], [], 0
    for item in stand:
        record = records.get(item.id)
        severity = bug_section.severity_of(item, record)
        if severity is None:
            unrated.append(_named(item))
        if item.id in held:
            continue
        refused = bug_section.why_no_fix(
            item, record, bug_section.fix_of(item, fixes.get(item.id)), engine["confirms"]
        )
        if refused is None:
            ready.append((item, severity))
        elif refused == bug_section.UNRATED:
            # Where the flow does not show the bug on staging first, a fix starts only
            # from a bug that was given a severity: nothing else holds this one back.
            to_rate += 1
    ready.sort(
        key=lambda found: (
            order.get(found[1] or "", len(order)),
            bug_section._reported(found[0], opened),
        )
    )
    # A bug whose last fix failed was tried: whether it is tried again is read from why it
    # failed, and until then it does not stand before the other work.
    tried = {
        item.id
        for item, _ in ready
        if (last := fixes.get(item.id)) is not None and last.state == "failed"
    }
    return {
        "bugs_ready": [
            {
                **_named(item),
                "severity": severity or "none",
                **({"fix_failed": failed.get(item.id, 1)} if item.id in tried else {}),
            }
            for item, severity in ready[:LISTED]
        ],
        "bugs_ready_count": len(ready),
        "bugs_untried_count": len(ready) - len(tried),
        "bugs_unrated": unrated[:LISTED],
        "bugs_unrated_count": len(unrated),
        "bugs_to_rate_count": to_rate,
    }


def given_lately(
    db: Session, project: ProjectRecord, now: datetime, apart: UUID | None = None
) -> set[str]:
    """The ready enhancements the turns of the last day were given to read, each turn
    having written down its own. ``apart``: the turn that is being given its own now."""
    found: set[str] = set()
    query = select(SupervisorIncident.facts).where(
        SupervisorIncident.kind == KIND,
        SupervisorIncident.project_id == project.id,
        SupervisorIncident.created_at > now - SAME_AGAIN,
    )
    if apart is not None:
        query = query.where(SupervisorIncident.id != apart)
    for facts in db.scalars(query):
        if (facts or {}).get("order") == ORDER:
            found.update(str(value) for value in facts.get("listed") or [])
    return found


def _issues(
    db: Session, project: ProjectRecord, held: set[UUID], given: set[str] | None = None
) -> dict[str, Any]:
    """The open issues that are no bugs: the ones in no section, the ones of no type,
    and the enhancements a queue could be made of."""
    bugs = issue_types.bugs_with_optional_stories(db, project.id)
    items = list(
        db.scalars(
            select(BacklogItem)
            .options(*LIGHT)
            .where(
                BacklogItem.project_id == project.id,
                BacklogItem.state.in_(OPEN_STATES),
                BacklogItem.issue_state.is_distinct_from("closed"),
                BacklogItem.workspace_review.is_distinct_from("planning"),
                BacklogItem.workspace_review.is_distinct_from(ARCHIVED_DRAFT),
                BacklogItem.id.not_in(bugs),
            )
            .order_by(BacklogItem.created_at)
            .limit(5000)
        )
    )
    types = issue_types.said(db, project.id, items) if items else {}
    sections = {
        section.id: section
        for section in db.scalars(
            select(ProjectSection).where(ProjectSection.project_id == project.id)
        )
    }
    at_work = (
        set(
            db.scalars(
                select(SandboxRun.item_id).where(
                    SandboxRun.item_id.in_([item.id for item in items]),
                    SandboxRun.state.in_(("queued", "running", "waiting")),
                )
            )
        )
        if items
        else set()
    )
    runs: dict[tuple[str, int | None, bool], bool] = {}
    unrouted, untyped, own, ready = [], [], [], []
    for item in items:
        if item.source == "github" and plan_record(item):
            # An Epic or a User Story that came in as an issue: its issues are the work.
            continue
        kind = types.get(item.id, (None, None))[0]
        section = sections.get(item.section_id) if item.section_id else None
        if section is None:
            unrouted.append(item)
        if kind is None:
            untyped.append(item)
            if section is not None and item.proposed_by == "supervisor":
                # An issue the supervisor wrote itself, published without a type: nobody
                # else is asked what it is, and no queue takes it until it is said.
                own.append(item)
        if (
            kind != "enhancement"
            or section is None
            or not section.flow_key
            or section.flow_key == BUG_FLOW
            or item.id in held
            or item.id in at_work
            or item.workspace_review not in (None, "approved")
        ):
            continue
        key = (section.flow_key, section.flow_version, is_produced(item))
        if key not in runs:
            runs[key] = plan_for_item(db, key[0], produced=key[2], version=key[1]) is not None
        if runs[key]:
            ready.append(item)
    # The ones no turn was given within the day stand first. Listed the oldest first and
    # nothing else, a turn was given the same twelve every time: on 13 December it read
    # twelve of the 153 that were ready in falcone-serverless, found each waiting for
    # something, and made no queue, turn after turn, with 141 it had never seen.
    given = given or set()
    unread = [item for item in ready if str(item.id) not in given]
    ready = unread + [item for item in ready if str(item.id) in given]
    return {
        "unrouted": [
            {**_named(item), **({"type": types[item.id][0]} if types[item.id][0] else {})}
            for item in unrouted[:SORTED_A_TURN]
        ],
        "unrouted_count": len(unrouted),
        "untyped": [_named(item) for item in untyped[:LISTED]],
        "untyped_count": len(untyped),
        "untyped_own": [_named(item) for item in own[:LISTED]],
        "untyped_own_count": len(own),
        "enhancements_ready": [_named(item) for item in ready[:LISTED]],
        "enhancements_ready_count": len(ready),
        "enhancements_unread_count": len(unread),
    }


def _skipped(db: Session, project: ProjectRecord) -> dict[str, Any]:
    """What the supervisor set aside and GitHub still shows as open. Setting an issue aside
    ends the work on it here and says nothing on GitHub: where it was set aside because it
    is done, it stood open there for good."""
    found = [
        item
        for item in db.scalars(
            select(BacklogItem)
            .options(*LIGHT)
            .where(
                BacklogItem.project_id == project.id,
                BacklogItem.state == "skipped",
                BacklogItem.source == "github",
                BacklogItem.issue_number.is_not(None),
                BacklogItem.issue_state == "open",
            )
            .order_by(BacklogItem.created_at)
            .limit(500)
        )
        if (item.facts or {}).get("skipped_by") == "supervisor"
    ]
    return {
        "skipped_open": [
            {
                **_named(item),
                "skipped_because": _words((item.facts or {}).get("skipped_reason"), 300),
            }
            for item in found[:LISTED]
        ],
        "skipped_open_count": len(found),
    }


def connected(db: Session, project: ProjectRecord) -> list[dict[str, Any]]:
    """The open issues of this project that an approved link of a connection ties to an
    issue of another project, with how that issue stands there: work the other project
    has done or has under way calls for its counterpart here before the rest."""
    pairs = db.execute(
        select(ConnectionFinding.source_id, ConnectionFinding.target_id)
        .join(ProjectConnection, ProjectConnection.id == ConnectionFinding.connection_id)
        .where(
            ProjectConnection.archived_at.is_(None),
            (ProjectConnection.first_id == project.id)
            | (ProjectConnection.second_id == project.id),
            ConnectionFinding.status == "approved",
            ConnectionFinding.source_kind == "issues",
            ConnectionFinding.target_kind == "issues",
            ConnectionFinding.source_id.is_not(None),
            ConnectionFinding.target_id.is_not(None),
        )
        .limit(2000)
    ).all()
    if not pairs:
        return []
    ids = {source for source, _t in pairs} | {target for _s, target in pairs}
    items = {
        item.id: item
        for item in db.scalars(select(BacklogItem).options(*LIGHT).where(BacklogItem.id.in_(ids)))
    }
    names: dict[UUID, str] = {
        key: name for key, name in db.execute(select(ProjectRecord.id, ProjectRecord.name))
    }
    at_work = set(
        db.scalars(
            select(SandboxRun.item_id).where(
                SandboxRun.item_id.in_(ids),
                SandboxRun.state.in_(("queued", "running", "waiting")),
            )
        )
    )
    rank = {"done": 0, "under way": 1, "open": 2}
    found = []
    seen: set[tuple[UUID, UUID]] = set()
    for source, target in pairs:
        one, other = items.get(source), items.get(target)
        if one is None or other is None:
            continue
        here, there = (one, other) if one.project_id == project.id else (other, one)
        if here.project_id != project.id or there.project_id == project.id:
            continue
        if here.state not in OPEN_STATES or here.issue_state == "closed":
            continue
        if (here.id, there.id) in seen:
            continue
        seen.add((here.id, there.id))
        stands = (
            "done"
            if there.state == "done" or there.issue_state == "closed"
            else "under way"
            if there.id in at_work
            else "open"
        )
        found.append(
            {
                **_named(here),
                "tied_to": {
                    "project": names.get(there.project_id),
                    "title": _words(there.title, 100),
                    **({"issue": there.issue_number} if there.issue_number else {}),
                    "stands": stands,
                },
            }
        )
    found.sort(key=lambda entry: rank[entry["tied_to"]["stands"]])
    return found[:LISTED]


def survey(
    db: Session,
    project: ProjectRecord,
    now: datetime | None = None,
    *,
    apart: UUID | None = None,
) -> dict[str, Any]:
    """What waits in the project and nobody took up, read by rule. No model is asked.
    ``apart``: the turn this is read for, whose own list is the one to give it."""
    now = now or datetime.now(UTC)
    queues, held = _queues(db, project)
    return {
        "project": project.name,
        "read_at": now.isoformat(),
        "lets_you": settings_of(project),
        # The namespace of the cluster the sandboxes of its runs work in, if any.
        "cluster_namespace": project.cluster_namespace,
        # Since when and why nothing starts on the project, when it is paused.
        "project_paused": paused(project),
        # Why no further run may start right now, as the budgets say it; None: there is room.
        "room": Budgets(sessionmaker()).refusal(db, project.id),
        **_runs(db, project, now),
        "queues": queues,
        **_bugs(db, project, held),
        **_issues(db, project, held, given_lately(db, project, now, apart)),
        **_skipped(db, project),
        "connected": connected(db, project),
        # The limits of tokens or of money that hold the project's reviews back now.
        "limits_held": limits.held(db, project),
        # The replacements of its services, and what of each waits (Q25).
        "replacements": _replacements(db, project),
    }


def _replacements(db: Session, project: ProjectRecord) -> list[dict[str, Any]]:
    """What waits of each replacement of a service of the project. Read only where one
    was said: the pages of a replacement are read whole."""
    if not Migrations.keys(db, project.id):
        return []
    return Migrations(sessionmaker(bind=db.get_bind())).of_project(db, project.id, project.name)


def stood_still(found: dict[str, Any]) -> list[str]:
    """The queues that stand with work in them, each with its counts: the same list
    again means that nothing of them moved."""
    return sorted(
        f"{queue['queue']}:{queue['waiting']}:{queue['failed']}"
        for queue in found["queues"]
        if queue["waiting"]
        and queue["state"] in ("paused", "draft")
        and not queue.get("administrator_starts")
    )


def stuck_since(
    found: dict[str, Any], last: SupervisorIncident | None, now: datetime
) -> datetime | None:
    """Since when the queues that stand have stood just so; None when none stands."""
    mark = stood_still(found)
    if not mark:
        return None
    kept = (last.facts or {}) if last is not None else {}
    since = kept.get("queues_since")
    if kept.get("queues") == mark and isinstance(since, str):
        return _aware(datetime.fromisoformat(since))
    if last is not None and "queues" not in kept and kept.get("signature") == signature(found):
        # A turn given before queues were marked, on just this state of things.
        return _aware(last.created_at)
    return now


def calls_for(found: dict[str, Any], now: datetime) -> list[str]:
    """Why the survey calls for a turn of the supervisor, one short reason each. None:
    nothing waits that it could take up."""
    reasons = []
    room = not found.get("room")
    if (found.get("project_paused") or {}).get("by") == "supervisor":
        reasons.append(PAUSED)
    stood = [
        run
        for run in found["paused_runs"]
        if run["by"] == "supervisor"
        and (
            not run.get("at") or now - _aware(datetime.fromisoformat(str(run["at"]))) >= PAUSED_FOR
        )
    ]
    if stood:
        reasons.append(f"{len(stood)} run(s) it paused stand")
    standing = [
        queue
        for queue in found["queues"]
        if queue["waiting"]
        and (
            (
                queue["state"] == "draft"
                and queue["made_by"] == "supervisor"
                and not queue.get("administrator_starts")
            )
            or (queue["state"] == "paused" and queue.get("paused_because"))
        )
    ]
    if standing and room:
        reasons.append(f"{len(standing)} queue(s) stand")
    if found.get("bugs_ready_count") and room:
        reasons.append(f"{found['bugs_ready_count']} bug(s) can be fixed and are in no queue")
    if found.get("unrouted_count"):
        reasons.append(f"{found['unrouted_count']} issue(s) {IN_NO_SECTION}")
    # Giving a severity or a type starts nothing: the budgets do not hold it back. Only
    # where the project lets the supervisor rate and type bugs by itself.
    lets = found.get("lets_you") or {}
    if found.get("bugs_to_rate_count") and lets.get("bug_unasked"):
        reasons.append(f"{found['bugs_to_rate_count']} bug(s) wait for a severity")
    if found.get("untyped_own_count") and lets.get("bug_unasked"):
        reasons.append(f"{found['untyped_own_count']} issue(s) it proposed have no type")
    # A paused queue that holds nothing to go on with keeps no other work back.
    enhancements_run = any(
        queue["kind"] == "enhancements"
        and (
            queue["state"] in ("draft", "running")
            or (queue["state"] == "paused" and (queue["waiting"] or queue.get("running")))
        )
        for queue in found["queues"]
    )
    if (
        found.get("enhancements_ready_count")
        and room
        and not enhancements_run
        # A bug whose fix failed waits for what a new run would lack as well: it is not
        # to keep every other piece of work of the project standing.
        and not found.get("bugs_untried_count", found.get("bugs_ready_count"))
        # Where every ready one was given to a turn within the day and left, they are
        # not put before it again until that day has passed.
        and found.get("enhancements_unread_count", found["enhancements_ready_count"])
    ):
        reasons.append(f"{found['enhancements_ready_count']} {ARE_READY}")
    if found.get("skipped_open_count"):
        reasons.append(f"{found['skipped_open_count']} issue(s) it skipped are open on GitHub")
    # A limit it cannot raise (set to nothing, or at the most the form takes) calls for
    # nothing: that one is the administrator's.
    raisable = [held for held in found.get("limits_held") or [] if held.get("most") is not None]
    if raisable:
        reasons.append(f"{len(raisable)} limit(s) of tokens or money hold its reviews back")
    moving = [entry for entry in found.get("replacements") or [] if entry.get("waits")]
    if moving:
        reasons.append(f"{len(moving)} replacement(s) of its services have work that waits")
    return reasons


def signature(found: dict[str, Any]) -> str:
    """The state of things a turn was given for: the same again is not asked again soon."""
    told = {
        "paused": sorted(run["run"] for run in found["paused_runs"]),
        "queues": sorted(
            f"{queue['queue']}:{queue['state']}:{queue['waiting']}:{queue['failed']}"
            for queue in found["queues"]
        ),
        "bugs": found.get("bugs_ready_count", 0),
        "unrouted": found.get("unrouted_count", 0),
        "enhancements": found.get("enhancements_ready_count", 0),
        "room": bool(found.get("room")),
    }
    # These two are said only where there is something to say, so that what was read
    # before they were looked at reads the same.
    untried = found.get("bugs_untried_count", told["bugs"])
    if untried != told["bugs"]:
        told["untried"] = untried
    if found.get("skipped_open_count"):
        told["skipped"] = found["skipped_open_count"]
    if found.get("bugs_to_rate_count"):
        told["to_rate"] = found["bugs_to_rate_count"]
    if found.get("untyped_own_count"):
        told["untyped_own"] = found["untyped_own_count"]
    if found.get("project_paused"):
        told["project_paused"] = True
    if found.get("cluster_namespace"):
        # Tests that waited for a cluster can run once the project works in a namespace.
        told["namespace"] = found["cluster_namespace"]
    if found.get("enhancements_unread_count"):
        # Ready ones no turn has read are another state of things than the same number
        # of ready ones that were all read and left.
        told["unread"] = found["enhancements_unread_count"]
    if found.get("replacements"):
        # What waits of each, with its numbers: a batch that grew is another state.
        told["replacements"] = sorted(
            f"{entry['replacement']}:{entry.get('stage')}:{'|'.join(entry.get('waits') or [])}"
            for entry in found["replacements"]
        )
    if found.get("limits_held"):
        # With what each is set to: a limit that was raised and is reached again is
        # another state of things.
        told["limits"] = sorted(
            f"{held['limit']}:{held['set_to']}" for held in found["limits_held"]
        )
    return hashlib.sha256(json.dumps(told, sort_keys=True).encode()).hexdigest()[:24]


class Standing:
    """Looks at the projects that let the supervisor work by itself, each a few minutes
    apart, and says which of them call for a turn."""

    def __init__(self) -> None:
        self._looked: dict[UUID, datetime] = {}

    def due(self, db: Session, now: datetime) -> list[SupervisorIncident]:
        found = []
        for project in db.scalars(select(ProjectRecord).where(ProjectRecord.archived_at.is_(None))):
            if not settings_of(project)["work_unasked"]:
                continue
            if project.paused_at is not None and project.paused_by != "supervisor":
                # What the administrator paused is theirs: nothing is taken up there.
                continue
            looked = self._looked.get(project.id)
            if looked is not None and now - looked < LOOK_EVERY:
                continue
            last = db.scalar(
                select(SupervisorIncident)
                .where(SupervisorIncident.kind == KIND, SupervisorIncident.project_id == project.id)
                .order_by(SupervisorIncident.created_at.desc())
                .limit(1)
            )
            if last is not None and last.state in ("open", "looking"):
                continue
            since = now - _aware(last.created_at) if last is not None else None
            if since is not None and since < SORT_EVERY:
                continue
            self._looked[project.id] = now
            read = survey(db, project, now)
            reasons = calls_for(read, now)
            unsorted = int(read.get("unrouted_count") or 0)
            unread = int(read.get("enhancements_unread_count") or 0)
            if since is not None and since < EVERY:
                # Within the hour only two things go on, and only while they get
                # somewhere. Sorting: fewer issues stand in no section than when the last
                # turn was given. Reading what is ready: the last turn made no queue of
                # the ones it was given, and ready ones it has not read are left.
                kept = (last.facts or {}) if last is not None else {}
                going = []
                before = kept.get("unsorted")
                if isinstance(before, int) and 0 < unsorted < before:
                    going += [reason for reason in reasons if reason.endswith(IN_NO_SECTION)]
                before = kept.get("unread")
                if unread and (
                    (isinstance(before, int) and unread < before)
                    # The order says something else now about what can run.
                    or (before is not None and kept.get("order") != ORDER)
                ):
                    going += [reason for reason in reasons if reason.endswith(ARE_READY)]
                reasons = going
            stood = stuck_since(read, last, now)
            stuck = stood is not None and now - stood >= STUCK_AFTER
            told_stuck = (
                stood is not None
                and last is not None
                and (last.facts or {}).get("stuck") == stood.isoformat()
            )
            if stuck and stood is not None and not told_stuck:
                # Once for each time they stick: within the hour too, and whatever the
                # signature says.
                reasons = [
                    *reasons,
                    f"{len(stood_still(read))} queue(s) have stood still since "
                    f"{stood:%d %b %H:%M} UTC",
                ]
            if not reasons:
                continue
            mark = signature(read)
            if (
                last is not None
                and (last.facts or {}).get("signature") == mark
                and now - _aware(last.created_at) < SAME_AGAIN
                and not (stuck and not told_stuck)
            ):
                continue
            found.append(
                SupervisorIncident(
                    kind=KIND,
                    ref=f"{project.id}:{now:%Y%m%d%H%M}",
                    state="open",
                    project_id=project.id,
                    summary=_words(
                        f"Work on {project.display_name or project.name} by itself: "
                        + "; ".join(reasons),
                        600,
                    ),
                    facts={
                        "signature": mark,
                        "reasons": reasons,
                        "project": project.name,
                        "unsorted": unsorted,
                        "queues": stood_still(read),
                        **({"queues_since": stood.isoformat()} if stood else {}),
                        **({"stuck": stood.isoformat()} if stuck and stood else {}),
                        # What this turn is given to read of what is ready, where it is
                        # asked to queue it: the next turn is given the others first.
                        **(
                            {
                                "unread": unread,
                                "order": ORDER,
                                "listed": [entry["item"] for entry in read["enhancements_ready"]],
                            }
                            if any(reason.endswith(ARE_READY) for reason in reasons)
                            else {}
                        ),
                    },
                )
            )
        return found


def asked(db: Session, incident: SupervisorIncident) -> str:
    """What a turn of the standing order is given: the order, and the survey read now."""
    project = db.get(ProjectRecord, incident.project_id) if incident.project_id else None
    if project is None or project.archived_at is not None:
        return (
            INSTRUCTIONS
            + f"\n\nIncident {incident.id}. The project is not there any more: close the "
            "incident and say so."
        )
    read = survey(db, project, apart=incident.id)
    stuck = (incident.facts or {}).get("stuck")
    warned = (
        f"\n\nThe queues that stand have stood just as they are since {stuck} (UTC), "
        "through the turns given for them: what was done did not move them, and saying "
        "again what they wait for will not. For each, find what stops it and act on it as "
        "step 2 says. Your report goes to the administrator at once: say first what you "
        "did, then, for anything only they can give, exactly what and for which issue."
        if stuck
        else ""
    )
    return (
        INSTRUCTIONS
        + warned
        + f"\n\nIncident {incident.id}. Project: {project.name}.\n\nWhat waits:\n"
        + json.dumps(read, indent=1, default=str)[:24_000]
    )


def digest_lines(sessions: sessionmaker[Session], since: datetime) -> list[str]:
    """For the day's digest: what the supervisor did by itself, since then, in each
    project that lets it work so. One line a project; none where nothing was done."""
    with sessions() as db:
        return _digest(db, since)


def _digest(db: Session, since: datetime) -> list[str]:
    lines = []
    for project in db.scalars(
        select(ProjectRecord)
        .where(ProjectRecord.archived_at.is_(None))
        .order_by(ProjectRecord.name)
    ):
        if not settings_of(project)["work_unasked"]:
            continue
        turns = int(
            db.scalar(
                select(func.count())
                .select_from(SupervisorIncident)
                .where(
                    SupervisorIncident.kind == KIND,
                    SupervisorIncident.project_id == project.id,
                    SupervisorIncident.created_at > since,
                )
            )
            or 0
        )
        done: dict[str, int] = {}
        waits = 0
        for tool, outcome, count in db.execute(
            select(SupervisorAction.tool, SupervisorAction.outcome, func.count())
            .where(
                SupervisorAction.project_id == project.id,
                SupervisorAction.created_at > since,
                SupervisorAction.kind != "read",
                SupervisorAction.outcome.in_(("applied", "pending")),
            )
            .group_by(SupervisorAction.tool, SupervisorAction.outcome)
        ):
            if outcome == "pending":
                waits += int(count)
            elif tool != "conclude_incident":
                done[str(tool)] = done.get(str(tool), 0) + int(count)
        if not turns and not done and not waits:
            continue
        did = ", ".join(f"{SAYS.get(tool, tool)} {count}" for tool, count in sorted(done.items()))
        lines.append(
            f"{project.display_name or project.name}, by itself: {turns} turn(s) of its own; "
            + (did if did else "nothing changed")
            + (f"; {waits} thing(s) wait for you" if waits else "")
            + "."
        )
    return lines


# How the digest names what a tool did.
SAYS: Final = {
    "route_item": "issues routed",
    "classify_issue": "issues typed",
    "rate_bug": "bugs rated",
    "report_bug": "bugs opened",
    "make_queue": "queues made",
    "start_queue": "queues started",
    "start_item": "items started",
    "start_section_run": "section runs started",
    "prepare_epic": "Epic plans prepared",
    "change_execution_plan": "plans changed",
    "resume_run": "runs let go on",
    "pause_run": "runs paused",
    "take_up_run": "runs taken up again",
    "retry_run": "runs tried again",
    "requeue_item": "items returned to their queue",
    "skip_item": "items skipped",
    "reopen_item": "items taken up again",
    "add_run_note": "notes for a run",
    "amend_run": "runs changed",
    "raise_limit": "limits of tokens or money raised",
    "cancel_run": "runs stopped",
    "pause_queue": "queues paused",
    "propose_items": "proposals of items",
    "run_replacement_check": "checks of a replacement started",
    "place_replacement_record": "records of a replacement placed",
    "carry_out_replacement": "batches of a replacement carried out",
    "plan_replacement": "plans of a replacement written",
}
