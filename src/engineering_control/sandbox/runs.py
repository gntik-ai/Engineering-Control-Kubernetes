"""Runs and their steps, as records.

The console creates a run and reads it; the launcher moves it forward. A run is ``queued``
until its first sandbox starts, ``running`` while a step runs or waits for its turn, and
ends ``succeeded``, ``failed`` or ``cancelled``. An account is leased to a step for as long
as the step is running: that, counted against the account's limit, is all a lease is.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

import structlog
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session, object_session, sessionmaker

from engineering_control.agent_models import worked_with
from engineering_control.dashboard import services
from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    ProjectNotFound,
    application_host,
    paused_refusal,
)
from engineering_control.db.models import (
    BacklogItem,
    Budget,
    EpicExecutionPlan,
    EvaluationCase,
    FlowVersion,
    KeptVolume,
    ModelBatch,
    ModelBatchRequest,
    ModelCallMark,
    ProjectEnvironment,
    ProjectEpic,
    ProjectIssueStory,
    ProjectRecord,
    ProjectSection,
    ProjectStoryEpic,
    ProjectUserStory,
    ProviderAccount,
    RunAmendment,
    RunEvent,
    SandboxRun,
    SandboxStep,
    SupervisorAction,
    SupervisorDefinition,
    SupervisorMessage,
    WorkQueue,
    WorkQueueEntry,
)
from engineering_control.engine import amend, catalogue, parts, provide, routing, stages
from engineering_control.engine.builtin import (
    BUILTIN,
    CANDIDATE_OF,
    COMMANDS_CHECK,
    FLOW_OF_KIND,
    MEASURE_SUSPECTS,
    MEASURE_WEIGHING,
    kind_of,
)
from engineering_control.engine.catalogue import REVIEW_TASKS, TASKS
from engineering_control.engine.catalogue import budget as flow_budget
from engineering_control.engine.document import Document, FlowInvalid, parse
from engineering_control.engine.library import (
    document_in_force,
    plan_for_item,
    section_action,
    section_word,
    traits,
)
from engineering_control.engine.records import in_force
from engineering_control.flow_library import EVALUATION, FLOW, WORK_KINDS
from engineering_control.models import calls
from engineering_control.models.providers import API_KEYS, FAMILY_OF, cost_of
from engineering_control.sandbox import deliver
from engineering_control.sandbox.execution_order import eligible, reserve_dispatch
from engineering_control.sandbox.pods import BENCH_PREFIX, identity_secret, workspace_claim

LOG = structlog.get_logger(__name__)

ACTIVE: Final = ("queued", "running", "waiting")
# The kind of run that is a turn of the supervisor's conversation.
CONVERSATION: Final = "supervisor_turn"
# A written case the supervisor's definition is tried on: a turn in a made-up project.
CASE: Final = "supervisor_case"
# The kind of run that puts one question of a review to a subscription's client.
QUESTION: Final = "question"
# The kinds of run that are no work on a project: they are not listed with the runs.
NOT_WORK: Final = (CONVERSATION, QUESTION, CASE)
FINISHED: Final = ("succeeded", "failed", "cancelled")
MAX_LOG_CHARACTERS: Final = 400_000
# How a run failed that taking it up again where it failed does not remove.
NOT_TAKEN_UP: Final = {
    "over_budget": "the time, the tokens or the money its flow allows are used up",
}
# A run that failed after it opened a pull request: for how long the platform looks at
# its pull request, and how often it takes the run up by itself before it asks.
LEFT_LOOKED_FOR: Final = timedelta(days=14)
LEFT_TIMES: Final = 2
# How long a step the cluster has no room for lets smaller ones pass, before it keeps the
# account it is given until it starts.
ROOM_PATIENCE: Final = timedelta(minutes=10)
# What a step's input holds of how the step went: not what the step is given again.
OF_ITS_GOING: Final = ("went", "prompt", "model", "notes", "chose")
# The most closed bugs one measurement of the reading of a fix is made on: each is two
# runs, and each run an agent's step on a subscription.
WEIGHING_BUGS_CEILING: Final = 20
# Clients that renew their sign-in in place need a volume of the account's own.
KEEPS_HOME: Final = frozenset({"chatgpt"})
# Whose API key pays for which client.
API_OF: Final = {"claude": "anthropic", "chatgpt": "openai"}
# The client that works with a key that is not of a client's own company: Codex can be
# pointed at OpenRouter, which Claude Code cannot be for a model that is not Anthropic's.
CLIENT_OF: Final = {"openrouter": "chatgpt"}


@dataclass(frozen=True)
class StepWork:
    """What the launcher needs to know about the step it is to move forward."""

    run_id: UUID
    run_kind: str
    run_data: dict[str, Any]
    cancel_requested: bool
    step_id: UUID
    name: str
    position: int
    state: str
    provider: str | None
    account_id: UUID | None
    pod_name: str | None
    attempt: int
    started_at: datetime | None
    input: dict[str, Any]
    # The namespace of the cluster the run's project was given to work in, if any.
    namespace: str | None = None


class LeaseHeld(Exception):
    """The step's turn came, and its project has no review tokens for its call: it is
    given no account and is not sent. What is short says why."""


@dataclass(frozen=True)
class Lease:
    account_id: UUID
    # The client that works in the sandbox: claude or chatgpt.
    provider: str
    generation: int
    # For an account with an API key: the provider whose key it is. The client is then
    # not given a sign-in but the gateway's address and a grant for the step.
    api: str | None = None
    gateway: dict[str, str] | None = None

    @property
    def keeps_home(self) -> bool:
        return self.api is None and self.provider in KEEPS_HOME


def _when(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def _worked_with(step: SandboxStep) -> dict[str, str] | None:
    """The model the step's agent worked with: what was kept when the step ended and, for
    a step that ended before that was kept, what its own log still says."""
    kept = (step.usage or {}).get("worked_with")
    if isinstance(kept, dict) and kept.get("model"):
        return kept
    if not step.provider or step.started_at is None:
        return None
    said = deliver.agent_model(step.provider, [{"stdout": step.log or ""}])
    return worked_with(step.provider, (step.input or {}).get("model"), said)


def _step_row(step: SandboxStep, *, with_log: bool) -> dict[str, Any]:
    usage = step.usage
    if usage and ("client_cost" in usage or "worked_with" in usage):
        usage = {
            name: value
            for name, value in usage.items()
            if name not in ("client_cost", "worked_with")
        }
    row: dict[str, Any] = {
        "id": str(step.id),
        "position": step.position,
        "name": step.name,
        "state": step.state,
        "provider": step.provider,
        "account_id": str(step.account_id) if step.account_id else None,
        "attempt": step.attempt,
        "exit_code": step.exit_code,
        "outcome": step.outcome,
        "detail": step.detail,
        "started_at": _when(step.started_at),
        "finished_at": _when(step.finished_at),
        "usage": usage,
    }
    if with_log:
        row["log"] = step.log or ""
        row["input"] = step.input
        row["output"] = _shown(step.output)
        row["worked_with"] = _worked_with(step)
    return row


_SHOWN_OF_A_FILE: Final = (
    "why",
    "summary",
    "summary_of",
    "lines",
    "test",
    "score",
    "cut",
    "group",
)


def _shown(output: dict[str, Any] | None) -> dict[str, Any] | None:
    """A step's output as the console may have it: the files of a change by name, never
    their content."""
    if not output or not isinstance(output.get("files"), list):
        return output
    files = [
        {
            "path": file.get("path"),
            "status": file.get("status"),
            # Why a search found the file, and what its summary says: never the file.
            **{key: file[key] for key in _SHOWN_OF_A_FILE if key in file},
        }
        for file in output["files"]
        if isinstance(file, dict)
    ]
    return {**{key: value for key, value in output.items() if key != "diff"}, "files": files}


def cluster_rule(namespace: str) -> str:
    """What the agents of a run are told when their sandbox works in a namespace of the
    cluster."""
    return (
        f"This sandbox is signed in to the Kubernetes cluster (KUBECONFIG is set) as an "
        f"account that may act in the namespace {namespace} and in no other; it cannot "
        "create a namespace. Tests that need a cluster run there: do not report the "
        f"cluster as missing without having tried. The sandbox reaches the cluster's API "
        "and nothing else of the cluster: what runs in the namespace is reached through "
        f"the API (logs, exec, a forwarded port). {namespace} is shared with what is "
        "installed there. Give everything you create a name and a label of this run's "
        "own, delete it when you are done, also after a failure, and never change or "
        "delete an object this run did not create. Never print a Secret's value or the "
        "account's token."
    )


def commands_of_project(project: ProjectRecord, toolchain: dict[str, Any]) -> dict[str, Any]:
    """What a run is told of how its project is installed and tested: the commands the
    administrator wrote on the project's page when there are any, in place of the ones
    of the platform's file that the caller read."""
    if project.cluster_namespace:
        # The run's agents are told where they stand on the cluster, with the project's
        # own rules.
        told = cluster_rule(project.cluster_namespace)
        rules = [str(rule) for rule in toolchain.get("rules") or []]
        toolchain = {**toolchain, "rules": [*rules, *([told] if told not in rules else [])]}
    kept = provide.additions_of(project.sandbox_additions)
    if kept:
        # What the project's runs are given beyond the image, by name.
        toolchain = {**toolchain, "additions": kept}
    written = provide.own_of(project.sandbox_additions)
    if written:
        # And the commands somebody wrote for a run of it, which the project kept.
        toolchain = {**toolchain, "own_additions": written}
    own = project.toolchain
    if own is None and (session := object_session(project)) is not None:
        from engineering_control.dashboard.command_profiles import selection

        profile = selection(session, project)
        own = profile.commands if profile else None
    if not isinstance(own, dict):
        return toolchain
    try:
        source = deliver.Toolchain.from_dict(own.get("source_commands"))
        prepare = deliver.profile_commands(own.get("install") or [], source.prepare)
        tests = deliver.profile_commands(own.get("tests") or [], source.tests)
    except ValueError:
        # What was written is checked when it is written; a record that cannot be read
        # any more leaves the run with the platform's file.
        return toolchain
    return {
        **toolchain,
        "prepare": prepare,
        "tests": tests,
        # The file's word on tools the sandbox lacks is about the file's commands.
        "note": None,
    }


def _accounts_of(step: SandboxStep) -> list[str]:
    """The providers whose accounts a step takes, most wanted first. A step that is
    paid by an API key takes an account with a key of the company whose client works:
    Anthropic's for Claude, OpenAI's for ChatGPT."""
    wanted = [name for name in str(step.provider or "").split(",") if name]
    paid = (step.input or {}).get("paid")
    if paid == "openrouter":
        # Codex works there with a model of another maker, whatever subscription the
        # step would otherwise have had.
        return ["openrouter"]
    if paid == "api":
        return [API_OF[name] for name in wanted if name in API_OF]
    if (step.input or {}).get("fallback") == "api":
        # Last, and only while every subscription of that client is at its limit: the
        # account paid by its company's key (Runs.lease).
        return [*wanted, *(API_OF[name] for name in wanted if name in API_OF)]
    return wanted


def _fallback_of(step: SandboxStep, provider: str) -> str | None:
    """The subscription whose limit lets the step take an account of ``provider``: the
    client an API key stands in for, when the step falls back to keys."""
    if (step.input or {}).get("fallback") != "api" or (step.input or {}).get("paid"):
        return None
    wanted = [name for name in str(step.provider or "").split(",") if name]
    return next(
        (name for name in wanted if API_OF.get(name) == provider and provider not in wanted),
        None,
    )


def item_facts(item: BacklogItem) -> dict[str, Any]:
    """What a run carries about the item it works on beyond its text: its labels, where
    it comes from, and what a run made it as."""
    facts = item.facts or {}
    labels = [str(label)[:100] for label in (item.issue_labels or [])[:50]]
    if item.type_confirmed and item.execution_type:
        labels = [
            item.execution_type,
            *(label for label in labels if label.casefold() not in ("bug", "enhancement")),
        ]
    return {
        "labels": labels,
        "by": "github" if item.source == "github" else (item.proposed_by or "administrator"),
        **({"kind": str(facts["kind"])} if facts.get("kind") else {}),
        **({"severity": str(facts["severity"])} if facts.get("severity") else {}),
        # The administrator let its run change the CI workflows (Backlog.allow_workflows).
        **({"workflows": True} if facts.get("workflows_allowed") else {}),
    }


def _run_row(run: SandboxRun) -> dict[str, Any]:
    return {
        "id": str(run.id),
        "kind": run.kind,
        "state": run.state,
        "title": run.title,
        "outcome": run.outcome,
        "detail": run.detail,
        "cancel_requested": run.cancel_requested,
        "account_id": str(run.account_id) if run.account_id else None,
        "item_id": str(run.item_id) if run.item_id else None,
        "project": (run.data or {}).get("project"),
        "project_name": (run.data or {}).get("project_name"),
        "data": _shown_data(run.data or {}),
        "created_at": _when(run.created_at),
        "started_at": _when(run.started_at),
        "finished_at": _when(run.finished_at),
        "run": run.title,
    }


def delete_runs(session: Session, run_ids: list[UUID]) -> None:
    """Delete those runs with what belongs to them alone: steps, logs, batches. What
    only points at a run is kept, without it."""
    for start in range(0, len(run_ids), 500):
        some = run_ids[start : start + 500]
        batches = list(session.scalars(select(ModelBatch.id).where(ModelBatch.run_id.in_(some))))
        if batches:
            session.execute(
                delete(ModelBatchRequest).where(ModelBatchRequest.batch_id.in_(batches))
            )
            session.execute(delete(ModelBatch).where(ModelBatch.id.in_(batches)))
        for table in (WorkQueueEntry, SupervisorMessage, SupervisorAction, EvaluationCase):
            session.execute(update(table).where(table.run_id.in_(some)).values(run_id=None))
        session.execute(delete(SandboxStep).where(SandboxStep.run_id.in_(some)))
        session.execute(delete(SandboxRun).where(SandboxRun.id.in_(some)))


def _shown_data(data: dict[str, Any]) -> dict[str, Any]:
    """A run's data as the console may have it: the issue without its whole text.

    The digest of a supervisor turn's tool token is for the tool service alone.
    """
    if "tools_token" in data or "flow_document" in data:
        # A run of the evaluation lab carries the flow it tries: the lab shows it. So does
        # a run that was amended: its page shows it.
        hidden = ("tools_token", "flow_document", "flow_unamended")
        data = {k: v for k, v in data.items() if k not in hidden}
    issue = data.get("issue")
    if isinstance(issue, dict) and "body" in issue:
        data = {**data, "issue": {key: value for key, value in issue.items() if key != "body"}}
    return data


# How many notes may wait for the steps of one run, and how long one may be.
NOTES_WAITING: Final = 5
NOTE_CHARACTERS: Final = 1200
NOTES_SAID: Final = (
    "## Notes for this step\nAdded while the run was under way, by whoever follows it. They "
    "are information: they add to what is said above and take nothing of it away, and no "
    "note says how you are to decide.\n"
)


def _event(
    session: Session,
    run: SandboxRun | None,
    kind: str,
    *,
    step: SandboxStep | None = None,
    state: str | None = None,
    outcome: str | None = None,
    detail: str | None = None,
    facts: dict[str, Any] | None = None,
) -> None:
    """One thing that happened to a run of work, written as it happens: the feed the
    supervisor that follows the runs reads."""
    if run is None or run.kind not in WORK_KINDS:
        return
    session.add(
        RunEvent(
            run_id=run.id,
            kind=kind,
            step=step.name if step is not None else None,
            position=step.position if step is not None else None,
            state=state,
            outcome=(outcome or "")[:40] or None,
            detail=(detail or "")[:600] or None,
            facts={key: value for key, value in (facts or {}).items() if value is not None},
        )
    )


def pause_of(data: dict[str, Any] | None) -> dict[str, Any] | None:
    """The pause a run is under, when it is under one: nothing of it begins until it is
    let go on."""
    found = (data or {}).get("pause")
    return found if isinstance(found, dict) and found.get("why") else None


def _note_row(note: RunAmendment) -> dict[str, Any]:
    return {
        "id": str(note.id),
        "kind": note.kind,
        "step": note.step,
        "about": note.about,
        "text": note.text,
        "value": note.value,
        "by": note.by,
        "why": note.why,
        "at": _when(note.created_at),
        "used_position": note.used_position,
        "used_at": _when(note.used_at),
        "taken_back_at": _when(note.taken_back_at),
    }


class Runs:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions
        # Steps the cluster has no room for, and since when. Kept by the launcher alone.
        self._no_room: dict[UUID, datetime] = {}

    # --- the console ---------------------------------------------------------------------

    def start_account_check(self, account_id: UUID) -> dict[str, Any]:
        """Try an account: one step that asks its client a trivial question."""
        with self.sessions.begin() as session:
            account = session.scalar(
                select(ProviderAccount)
                .where(ProviderAccount.id == account_id, ProviderAccount.archived_at.is_(None))
                .with_for_update()
            )
            if account is None:
                raise ProjectNotFound(str(account_id))
            if account.credential_generation < 1 or account.state == "signed_out":
                raise ProjectInvalid("Sign the account in first: there is nothing to try yet")
            busy = session.scalar(
                select(func.count())
                .select_from(SandboxRun)
                .where(
                    SandboxRun.kind == "account_check",
                    SandboxRun.account_id == account.id,
                    SandboxRun.state.in_(ACTIVE),
                )
            )
            if busy:
                raise ProjectConflict(f"{account.name} is already being tried")
            run = SandboxRun(
                kind="account_check",
                state="queued",
                title=f"Try {account.name}",
                account_id=account.id,
                cancel_requested=False,
                data={"provider": account.provider, "account": account.name},
            )
            session.add(run)
            session.flush()
            session.add(
                SandboxStep(
                    run_id=run.id,
                    position=1,
                    name="check",
                    state="pending",
                    provider=account.provider,
                    account_id=account.id,
                    attempt=0,
                )
            )
            session.flush()
            return _run_row(run)

    # --- a question put to a subscription -------------------------------------------------

    def subscription_ready(self, provider: str) -> bool:
        """Whether a subscription of that client is signed in and may be used."""
        with self.sessions() as session:
            return bool(
                session.scalar(
                    select(func.count())
                    .select_from(ProviderAccount)
                    .where(
                        ProviderAccount.provider == provider,
                        ProviderAccount.archived_at.is_(None),
                        ProviderAccount.paused.is_(False),
                        ProviderAccount.sealed_key.is_(None),
                        ProviderAccount.credential_generation >= 1,
                        ProviderAccount.state.in_(("ready", "unchecked", "limited")),
                    )
                )
            )

    def start_question(
        self,
        *,
        provider: str,
        model: str,
        system: str,
        prompt: str,
        title: str,
        who: dict[str, str] | None = None,
    ) -> UUID:
        """A run with one step: the client of a subscription of that provider is given
        the question, with no tool and nothing to work on, and what it says is kept."""
        with self.sessions.begin() as session:
            run = SandboxRun(
                kind=QUESTION,
                state="queued",
                title=title[:300],
                cancel_requested=False,
                data={
                    "provider": provider,
                    "model": model,
                    "system": system,
                    "prompt": prompt,
                    # Who asked, for the ticket of the call.
                    **({"who": who} if who else {}),
                },
            )
            session.add(run)
            session.flush()
            session.add(
                SandboxStep(
                    run_id=run.id,
                    position=1,
                    name="answer",
                    state="pending",
                    provider=provider,
                    attempt=0,
                )
            )
            session.flush()
            return run.id

    def question_state(self, run_id: UUID) -> dict[str, Any]:
        """Where a question stands: the run's state and outcome, what was answered, and
        the account that answered."""
        with self.sessions() as session:
            run = session.get(SandboxRun, run_id)
            if run is None or run.kind != QUESTION:
                return {"state": "failed", "outcome": "gone", "detail": "The question is gone."}
            step = session.scalar(
                select(SandboxStep)
                .where(SandboxStep.run_id == run_id, SandboxStep.name == "answer")
                .order_by(SandboxStep.position.desc())
                .limit(1)
            )
            account = (
                session.get(ProviderAccount, step.account_id)
                if step is not None and step.account_id
                else None
            )
            return {
                "state": run.state,
                "outcome": run.outcome,
                # Whether it was given an account: until then it waits in the line,
                # and the time it may take has not begun.
                "sent": step is not None and step.account_id is not None,
                "detail": (step.detail if step is not None else None) or run.detail,
                "step_outcome": step.outcome if step is not None else None,
                "output": dict(step.output) if step is not None and step.output else None,
                "account_id": account.id if account is not None else None,
                "account": account.name if account is not None else "",
            }

    def forget_question(self, run_id: UUID) -> None:
        """A question that ended leaves nothing behind: its answer was taken."""
        with self.sessions.begin() as session:
            run = session.get(SandboxRun, run_id)
            if run is not None and run.kind == QUESTION and run.state in FINISHED:
                delete_runs(session, [run.id])

    def start_item(
        self,
        item_id: UUID,
        *,
        toolchain: dict[str, Any],
        max_rounds: int | None = None,
        queue_entry: UUID | None = None,
        candidate: str | None = None,
        held_by: str | None = None,
    ) -> dict[str, Any]:
        """Start work on a backlog item: the run its section's flow says. With
        ``candidate``, the run follows that flow instead, which has to be one that is
        tried beside the section's own. With ``held_by``, the run is paused from the
        start, for that one to give it notes first and then let it go on.

        Most items are delivered: a run implements what the item asks for, has it reviewed
        and tested, and then waits for the administrator before anything reaches GitHub.
        In a section that audits, an item that is not a finding is a request, and the run
        is an audit of what it names.
        """
        with self.sessions.begin() as session:
            session.scalar(
                select(ProjectRecord.id)
                .join(BacklogItem, BacklogItem.project_id == ProjectRecord.id)
                .where(BacklogItem.id == item_id)
                .with_for_update(of=ProjectRecord)
            )
            found = session.execute(
                select(BacklogItem, ProjectRecord, ProjectSection)
                .join(ProjectRecord, BacklogItem.project_id == ProjectRecord.id)
                .outerjoin(ProjectSection, BacklogItem.section_id == ProjectSection.id)
                .where(BacklogItem.id == item_id, ProjectRecord.archived_at.is_(None))
                .with_for_update(of=BacklogItem)
            ).first()
            if found is None:
                raise ProjectNotFound(str(item_id))
            item, project, section = found
            entry = reserve_dispatch(session, item, queue_entry)
            if entry is not None and (execution := session.get(EpicExecutionPlan, entry.queue_id)):
                if reason := eligible(session, item, section):
                    raise ProjectConflict(reason)
                parents = execution.data.get("parents", {}).get(str(item.id), [])
                if not session.scalar(
                    select(ProjectIssueStory.story_id)
                    .join(ProjectUserStory, ProjectUserStory.id == ProjectIssueStory.story_id)
                    .join(ProjectStoryEpic, ProjectStoryEpic.story_id == ProjectUserStory.id)
                    .join(ProjectEpic, ProjectEpic.id == ProjectStoryEpic.epic_id)
                    .where(
                        ProjectEpic.id == execution.epic_id,
                        ProjectEpic.closed_at.is_(None),
                        ProjectEpic.archived_at.is_(None),
                        ProjectUserStory.closed_at.is_(None),
                        ProjectUserStory.archived_at.is_(None),
                        ProjectIssueStory.item_id == item.id,
                        ProjectIssueStory.story_id.in_([UUID(s) for s in parents]),
                    )
                    .limit(1)
                ):
                    raise ProjectConflict(
                        "The Issue is no longer linked to a Story in the approved plan."
                    )
            if refusal := paused_refusal(project):
                raise ProjectConflict(refusal)
            # Work on a service that a connected project is replacing is not started.
            if held := services.hold(session, item):
                raise services.Held(held)
            if item.workspace_review not in (None, "approved"):
                raise ProjectConflict(
                    "This workspace issue is awaiting approval or synchronization"
                )
            if item.state not in ("proposed", "accepted"):
                raise ProjectInvalid("The item is not open any more")
            if section is None:
                raise ProjectInvalid("Route the item to a section first")
            plan = plan_for_item(
                session, section.flow_key, produced=is_produced(item), version=section.flow_version
            )
            if candidate is not None:
                if CANDIDATE_OF.get(candidate) != section.flow_key:
                    raise ProjectInvalid(
                        f"{candidate} is not tried beside the flow of the section {section.name}"
                    )
                plan = plan_for_item(session, candidate, produced=is_produced(item))
            if plan is None:
                raise ProjectInvalid(
                    f"The section {section.name} has no flow that can run here. Assign "
                    "Deliver issue to it on the project's page."
                    if section.flow_key is None
                    else f"The flow of the section {section.name} cannot run on this "
                    "platform yet. Assign another one on the project's page."
                )
            repository = item.repository or project.source_repository
            if not repository:
                raise ProjectInvalid("Connect a repository to the project first")
            busy = session.scalar(
                select(func.count())
                .select_from(SandboxRun)
                .where(SandboxRun.item_id == item.id, SandboxRun.state.in_(ACTIVE))
            )
            if busy:
                raise ProjectConflict("A run for this item is already under way")
            flow, mode = plan
            found_flow = document_in_force(
                session, flow, section.flow_version if flow == section.flow_key else None
            )
            if found_flow is None:  # ``plan_for_item`` names only flows that are in force
                raise ProjectInvalid(f"The flow {flow} is not in force")
            document, flow_version = found_flow
            kind = kind_of(flow)
            numbered = item.issue_number is not None
            title = f"#{item.issue_number} {item.title}" if numbered else item.title
            if mode == "scope":
                title = f"{section_word(document)}: {title}"
            run = SandboxRun(
                kind=kind,
                state="queued",
                title=title[:300],
                project_id=project.id,
                item_id=item.id,
                cancel_requested=False,
                data={},
            )
            session.add(run)
            session.flush()
            start = document.start
            common = {
                # The flow the run follows, at the version in force now: it keeps it.
                "flow": _followed(session, document, flow, flow_version),
                "project": project.name,
                "project_name": project.display_name,
                "repository": repository,
                "base_branch": project.default_branch or "main",
                "toolchain": commands_of_project(project, toolchain),
                # What the item is, for an If of the flow to ask about.
                "item": item_facts(item),
            }
            if traits(document)["browses"] and not project.application_url:
                raise ProjectInvalid(
                    "Say where the project's application runs first, on the project's page"
                )
            if traits(document)["browses"] or (
                traits(document)["stages"] and project.application_url
            ):
                common = {**common, "application": application_of(project)}
            if mode == "scope":
                run.data = {
                    **common,
                    "section": section.key,
                    "scope": {"title": item.title, "text": item.description or ""},
                }
            else:
                name = f"issue-{item.issue_number}" if numbered else f"item-{item.id.hex[:8]}"
                run.data = {
                    **common,
                    "branch": f"engineering-control/{name}-{run.id.hex[:8]}",
                    # What is to be done. For an issue of the repository its text is read
                    # from GitHub when the run starts; an item of the platform's own
                    # carries its text itself.
                    "issue": {
                        "number": item.issue_number,
                        "title": item.title,
                        "url": item.issue_url,
                        **({} if numbered else {"body": item.description or ""}),
                    },
                }
                if max_rounds is not None:
                    # More rounds of correction than usual, granted for this run.
                    run.data = {**run.data, "max_rounds": int(max_rounds)}
            if held_by:
                # Paused before its first step begins: nothing of it runs until it is
                # let go on.
                why = "Started held, to be given its notes first."
                run.data = {
                    **run.data,
                    "pause": {"why": why, "by": held_by[:16], "at": _when(datetime.now(UTC))},
                }
                _event(session, run, "paused", detail=why, facts={"by": held_by[:16]})
            session.add(
                SandboxStep(run_id=run.id, position=1, name=start, state="pending", attempt=0)
            )
            if entry is not None:
                entry.run_id, entry.state, entry.detail = run.id, "running", None
            # Starting work on an item is deciding that it is wanted.
            if item.state == "proposed":
                item.state = "accepted"
            session.flush()
            return _run_row(run)

    def start_commands_check(self, project: str, *, toolchain: dict[str, Any]) -> dict[str, Any]:
        """Try a project's commands: clone its repository, install it and run its tests,
        as the next run of any flow would, without an agent."""
        with self.sessions.begin() as session:
            record = session.scalar(
                select(ProjectRecord)
                .where(ProjectRecord.name == project, ProjectRecord.archived_at.is_(None))
                .with_for_update()
            )
            if record is None:
                raise ProjectNotFound(project)
            if refusal := paused_refusal(record):
                raise ProjectConflict(refusal)
            if not record.source_repository:
                raise ProjectInvalid("Connect a repository to the project first")
            document = COMMANDS_CHECK
            under_way = session.scalars(
                select(SandboxRun.data).where(
                    SandboxRun.project_id == record.id,
                    SandboxRun.kind == FLOW,
                    SandboxRun.state.in_(ACTIVE),
                )
            )
            if any(
                ((data or {}).get("flow") or {}).get("key") == document.key for data in under_way
            ):
                raise ProjectConflict("The commands of this project are being tried already")
            run = SandboxRun(
                kind=FLOW,
                state="queued",
                title=f"Trying the commands of {record.display_name}"[:300],
                project_id=record.id,
                cancel_requested=False,
                data={
                    "flow": {"key": document.key, "version": 0, "sha256": document.sha256()},
                    # The run carries what it follows: it is no flow of the library.
                    "flow_document": document.as_dict(),
                    "project": record.name,
                    "project_name": record.display_name,
                    "repository": record.source_repository,
                    "base_branch": record.default_branch or "main",
                    "toolchain": commands_of_project(record, toolchain),
                },
            )
            session.add(run)
            session.flush()
            session.add(
                SandboxStep(
                    run_id=run.id, position=1, name=document.start, state="pending", attempt=0
                )
            )
            session.flush()
            return _run_row(run)

    def start_suspects_measure(self, project: str, *, toolchain: dict[str, Any]) -> dict[str, Any]:
        """Start a run that asks the map of the project's code about every closed bug
        whose fix is known. No agent works in it and no model is asked."""
        with self.sessions.begin() as session:
            record = session.scalar(
                select(ProjectRecord)
                .where(ProjectRecord.name == project, ProjectRecord.archived_at.is_(None))
                .with_for_update()
            )
            if record is None:
                raise ProjectNotFound(project)
            if refusal := paused_refusal(record):
                raise ProjectConflict(refusal)
            if not record.source_repository:
                raise ProjectInvalid("Connect a repository to the project first")
            document = MEASURE_SUSPECTS
            under_way = session.scalars(
                select(SandboxRun.data).where(
                    SandboxRun.project_id == record.id,
                    SandboxRun.kind == FLOW,
                    SandboxRun.state.in_(ACTIVE),
                )
            )
            if any(
                ((data or {}).get("flow") or {}).get("key") == document.key for data in under_way
            ):
                raise ProjectConflict("The ranking of this project is being measured already")
            run = SandboxRun(
                kind=FLOW,
                state="queued",
                title=f"Measuring where bugs are looked for in {record.display_name}"[:300],
                project_id=record.id,
                cancel_requested=False,
                data={
                    "flow": {"key": document.key, "version": 0, "sha256": document.sha256()},
                    # The run carries what it follows: it is no flow of the library.
                    "flow_document": document.as_dict(),
                    "project": record.name,
                    "project_name": record.display_name,
                    "repository": record.source_repository,
                    "base_branch": record.default_branch or "main",
                    "toolchain": commands_of_project(record, toolchain),
                },
            )
            session.add(run)
            session.flush()
            session.add(
                SandboxStep(
                    run_id=run.id, position=1, name=document.start, state="pending", attempt=0
                )
            )
            session.flush()
            return _run_row(run)

    def start_weighing_measure(
        self, project: str, *, toolchain: dict[str, Any], bugs: int
    ) -> list[dict[str, Any]]:
        """Start the runs that try the reading of a fix on past fixes: for each of the
        closed bugs chosen, its own fix read against its report, and the fix of another
        closed bug read against the same report. Each run has one agent step, of a
        subscription, and asks the decision model and the third model the project names
        where the reading comes to them. Nothing is published."""
        from engineering_control.dashboard import bug_fixes

        with self.sessions.begin() as session:
            record = session.scalar(
                select(ProjectRecord)
                .where(ProjectRecord.name == project, ProjectRecord.archived_at.is_(None))
                .with_for_update()
            )
            if record is None:
                raise ProjectNotFound(project)
            if refusal := paused_refusal(record):
                raise ProjectConflict(refusal)
            if not record.source_repository:
                raise ProjectInvalid("Connect a repository to the project first")
            document = MEASURE_WEIGHING
            under_way = session.scalars(
                select(SandboxRun.data).where(
                    SandboxRun.project_id == record.id,
                    SandboxRun.kind == FLOW,
                    SandboxRun.state.in_(ACTIVE),
                )
            )
            if any(
                ((data or {}).get("flow") or {}).get("key") == document.key for data in under_way
            ):
                raise ProjectConflict("The reading of a fix is being measured already")
            # The bugs closed last whose fix is one commit that can be checked out.
            known = [
                case
                for case in bug_fixes.cases(session, record.id)
                if case.get("sha") and case.get("number")
            ]
            if len(known) < 2:
                raise ProjectInvalid(
                    "The reading of a fix is measured on closed bugs whose fix is a commit "
                    "that is known, and this project has fewer than two"
                )
            chosen = known[: max(1, min(int(bugs), WEIGHING_BUGS_CEILING))]
            group = str(uuid4())
            started = []
            for place, case in enumerate(chosen):
                # Another closed bug's fix, read against this bug's report: the one
                # closed before it. A change that was merged, and is not its fix.
                other = known[(place + 1) % len(known)]
                for kind, of in (("own", case), ("other", other)):
                    run = SandboxRun(
                        kind=FLOW,
                        state="queued",
                        title=(
                            f"Reading the fix of #{of['number']} against #{case['number']} "
                            f"{case['title']}"
                        )[:300],
                        project_id=record.id,
                        cancel_requested=False,
                        data={
                            "flow": {
                                "key": document.key,
                                "version": 0,
                                "sha256": document.sha256(),
                            },
                            "flow_document": document.as_dict(),
                            "project": record.name,
                            "project_name": record.display_name,
                            "repository": record.source_repository,
                            "base_branch": record.default_branch or "main",
                            "toolchain": commands_of_project(record, toolchain),
                            "at_commit": of["sha"],
                            "with_parent": True,
                            "issue": {
                                "number": case["number"],
                                "title": case["title"],
                                "url": case.get("url"),
                            },
                            "measure": {
                                "group": group,
                                "kind": kind,
                                "bug": case["number"],
                                "fix_of": of["number"],
                                "pull": of.get("pull"),
                            },
                        },
                    )
                    session.add(run)
                    session.flush()
                    session.add(
                        SandboxStep(
                            run_id=run.id,
                            position=1,
                            name=document.start,
                            state="pending",
                            attempt=0,
                        )
                    )
                    started.append(run)
            session.flush()
            return [_run_row(run) for run in started]

    def start_summaries(
        self, project: str, *, document: Document, toolchain: dict[str, Any]
    ) -> dict[str, Any]:
        """Start a run that summarises a project's code by the flow it is handed: the
        files that have no summary of what they now say, a batch at a time."""
        with self.sessions.begin() as session:
            record = session.scalar(
                select(ProjectRecord)
                .where(ProjectRecord.name == project, ProjectRecord.archived_at.is_(None))
                .with_for_update()
            )
            if record is None:
                raise ProjectNotFound(project)
            if refusal := paused_refusal(record):
                raise ProjectConflict(refusal)
            if not record.source_repository:
                raise ProjectInvalid("Connect a repository to the project first")
            under_way = session.scalars(
                select(SandboxRun.data).where(
                    SandboxRun.project_id == record.id,
                    SandboxRun.kind == FLOW,
                    SandboxRun.state.in_(ACTIVE),
                )
            )
            if any(
                ((data or {}).get("flow") or {}).get("key") == document.key for data in under_way
            ):
                raise ProjectConflict("The code of this project is being summarised already")
            run = SandboxRun(
                kind=FLOW,
                state="queued",
                title=f"Summarising the code of {record.display_name}"[:300],
                project_id=record.id,
                cancel_requested=False,
                data={
                    "flow": {"key": document.key, "version": 0, "sha256": document.sha256()},
                    # The run carries what it follows: it is no flow of the library.
                    "flow_document": document.as_dict(),
                    "project": record.name,
                    "project_name": record.display_name,
                    "repository": record.source_repository,
                    "base_branch": record.default_branch or "main",
                    "toolchain": commands_of_project(record, toolchain),
                },
            )
            session.add(run)
            session.flush()
            session.add(
                SandboxStep(
                    run_id=run.id, position=1, name=document.start, state="pending", attempt=0
                )
            )
            session.flush()
            return _run_row(run)

    def start_delivery(self, item_id: UUID, *, toolchain: dict[str, Any]) -> dict[str, Any]:
        """The older name of ``start_item``, from when every item was delivered."""
        return self.start_item(item_id, toolchain=toolchain)

    def start_for_section(
        self, project: str, section: str, *, scope: str, toolchain: dict[str, Any]
    ) -> dict[str, Any]:
        """Start what a section runs by itself to produce items: an audit of the code, or
        a search for enhancements. ``scope`` narrows it, in the administrator's words;
        empty means the whole repository."""
        with self.sessions.begin() as session:
            record = session.scalar(
                select(ProjectRecord)
                .where(ProjectRecord.name == project, ProjectRecord.archived_at.is_(None))
                .with_for_update()
            )
            if record is None:
                raise ProjectNotFound(project)
            if refusal := paused_refusal(record):
                raise ProjectConflict(refusal)
            found = session.scalar(
                select(ProjectSection).where(
                    ProjectSection.project_id == record.id, ProjectSection.key == section
                )
            )
            if found is None:
                raise ProjectNotFound(section)
            in_force_now = (
                document_in_force(session, found.flow_key, found.flow_version)
                if found.flow_key
                else None
            )
            if in_force_now is None or section_action(in_force_now[0]) is None:
                raise ProjectInvalid(
                    f"The section {found.name} has no flow that produces items by itself"
                )
            document, flow_version = in_force_now
            kind = kind_of(document.key)
            if not record.source_repository:
                raise ProjectInvalid("Connect a repository to the project first")
            busy = session.scalar(
                select(func.count())
                .select_from(SandboxRun)
                .where(
                    SandboxRun.project_id == record.id,
                    SandboxRun.kind == kind,
                    SandboxRun.item_id.is_(None),
                    SandboxRun.state.in_(ACTIVE),
                )
            )
            if kind == FLOW:
                # Every flow made here is the same kind of run: which one, the run says.
                busy = sum(
                    1
                    for data in session.scalars(
                        select(SandboxRun.data).where(
                            SandboxRun.project_id == record.id,
                            SandboxRun.kind == kind,
                            SandboxRun.item_id.is_(None),
                            SandboxRun.state.in_(ACTIVE),
                        )
                    )
                    if ((data or {}).get("flow") or {}).get("key") == document.key
                )
            if busy:
                raise ProjectConflict(f"{document.name} is already under way for this project")
            narrowed = " ".join(scope.split())[:2000]
            what = section_word(document)
            where = narrowed[:200] if narrowed else "the whole repository"
            if traits(document)["browses"]:
                if not record.application_url:
                    raise ProjectInvalid(
                        "Say where the project's application runs first, on the project's page"
                    )
                where = narrowed[:200] if narrowed else "the whole application"
            run = SandboxRun(
                kind=kind,
                state="queued",
                title=f"{what}: {where}"[:300],
                project_id=record.id,
                cancel_requested=False,
                data={
                    "flow": _followed(session, document, document.key, flow_version),
                    "project": record.name,
                    "project_name": record.display_name,
                    "repository": record.source_repository,
                    "base_branch": record.default_branch or "main",
                    "toolchain": commands_of_project(record, toolchain),
                    "section": found.key,
                    "scope": {"title": "", "text": narrowed},
                    **(
                        {"application": application_of(record)}
                        if traits(document)["browses"]
                        else {}
                    ),
                },
            )
            session.add(run)
            session.flush()
            session.add(
                SandboxStep(
                    run_id=run.id,
                    position=1,
                    name=document.start,
                    state="pending",
                    attempt=0,
                )
            )
            session.flush()
            return _run_row(run)

    def for_items(self, item_ids: list[str]) -> dict[str, dict[str, Any]]:
        """The latest run of each of the items, by item."""
        if not item_ids:
            return {}
        wanted = [UUID(item_id) for item_id in item_ids]
        with self.sessions() as session:
            runs = session.scalars(
                select(SandboxRun)
                .where(SandboxRun.item_id.in_(wanted))
                .order_by(SandboxRun.created_at)
            ).all()
            return {
                str(run.item_id): {"id": str(run.id), "state": run.state, "outcome": run.outcome}
                for run in runs
            }

    def inbox(self) -> list[dict[str, Any]]:
        """Runs that wait for the administrator."""
        with self.sessions() as session:
            waiting = session.scalars(
                select(SandboxRun)
                .where(SandboxRun.state == "waiting")
                .order_by(SandboxRun.created_at)
            ).all()
            return (
                [
                    {
                        "kind": "run_waiting",
                        "project": (run.data or {}).get("project"),
                        "project_name": (run.data or {}).get("project_name"),
                        "section": None,
                        "count": 1,
                        "detail": run.detail,
                        "run_id": str(run.id),
                        "run": run.title,
                        "outcome": run.outcome,
                    }
                    for run in waiting
                ]
                + [
                    # A run held at the end of its step waits for whoever lets it go on.
                    {
                        "kind": "run_paused",
                        "project": (run.data or {}).get("project"),
                        "project_name": (run.data or {}).get("project_name"),
                        "section": None,
                        "count": 1,
                        "detail": f"Paused by the {held.get('by') or 'administrator'}: "
                        f"{held['why']}",
                        "run_id": str(run.id),
                        "run": run.title,
                        "since": held.get("at"),
                    }
                    for run in session.scalars(
                        select(SandboxRun)
                        .where(
                            SandboxRun.state.in_(("queued", "running")),
                            SandboxRun.kind.in_(WORK_KINDS),
                        )
                        .order_by(SandboxRun.created_at)
                    )
                    if (held := pause_of(run.data)) is not None
                ]
                + [
                    # A pull request the platform opened, open still, that no run follows
                    # and that the platform does not take up by itself (any more).
                    {
                        "kind": "pull_request_left",
                        "project": (run.data or {}).get("project"),
                        "project_name": (run.data or {}).get("project_name"),
                        "section": None,
                        "count": 1,
                        "detail": str(left.get("said") or ""),
                        "run_id": str(run.id),
                        "run": run.title,
                        "pull_request": ((run.data or {}).get("pull_request") or {}).get("number"),
                        "since": left.get("at"),
                    }
                    for run in session.scalars(
                        select(SandboxRun)
                        .where(
                            SandboxRun.state == "failed",
                            SandboxRun.kind.in_(WORK_KINDS),
                            SandboxRun.finished_at >= datetime.now(UTC) - LEFT_LOOKED_FOR,
                        )
                        .order_by(SandboxRun.finished_at)
                    )
                    if (left := (run.data or {}).get("left") or {}).get("asks")
                ]
            )

    def left_behind(self, *, at_most: int = 20) -> list[dict[str, Any]]:
        """The runs that failed after they opened a pull request and that nothing
        follows, in the projects that let the platform take such runs up by itself:
        each with its repository, its pull request and what the platform noted of it
        before. A pull request that was closed is not looked at again."""
        found: list[dict[str, Any]] = []
        with self.sessions() as session:
            runs = session.scalars(
                select(SandboxRun)
                .where(
                    SandboxRun.state == "failed",
                    SandboxRun.kind.in_(WORK_KINDS),
                    SandboxRun.finished_at >= datetime.now(UTC) - LEFT_LOOKED_FOR,
                )
                .order_by(SandboxRun.finished_at)
            ).all()
            allowed: dict[UUID, bool] = {}
            releases: dict[UUID, bool] = {}
            for run in runs:
                data = run.data or {}
                pull = data.get("pull_request") or {}
                left = data.get("left") or {}
                if (
                    not isinstance(pull.get("number"), int)
                    or not data.get("repository")
                    or data.get("evaluation")
                    or left.get("state") == "closed"
                    or run.project_id is None
                ):
                    continue
                if run.project_id not in allowed:
                    project = session.get(ProjectRecord, run.project_id)
                    allowed[run.project_id] = bool(
                        project is not None
                        and paused_refusal(project) is None
                        and (project.unasked or {}).get("follow_unasked")
                    )
                if not allowed[run.project_id]:
                    continue
                if run.item_id is not None and session.scalar(
                    select(SandboxRun.id)
                    .where(
                        SandboxRun.item_id == run.item_id,
                        SandboxRun.kind.in_(WORK_KINDS),
                        SandboxRun.created_at > run.created_at,
                    )
                    .limit(1)
                ):
                    # The work went on in a later run: that one is followed, not this.
                    continue
                if run.project_id not in releases:
                    # Whether the project says how a merge reaches its staging: only
                    # then can the platform do more for a merge than wait again.
                    releases[run.project_id] = any(
                        (kept or {}).get("workflow")
                        for kept in session.scalars(
                            select(ProjectEnvironment.release).where(
                                ProjectEnvironment.project_id == run.project_id
                            )
                        )
                    )
                found.append(
                    {
                        "run_id": run.id,
                        "title": run.title,
                        "detail": run.detail,
                        "repository": str(data["repository"]),
                        "number": int(pull["number"]),
                        "sha": str(pull.get("sha") or ""),
                        "merged": bool(pull.get("merged")),
                        "releases": releases[run.project_id],
                        "repairs": len(data.get("repairs") or []),
                        "times": int(left.get("times") or 0),
                        "left": dict(left),
                    }
                )
                if len(found) >= at_most:
                    break
        return found

    def note_left(self, run_id: UUID, **facts: Any) -> None:
        """Keep what the platform found of a failed run's pull request: how it stands,
        how often the platform took the run up by itself, and whether the administrator
        is asked."""
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SandboxRun).where(SandboxRun.id == run_id).with_for_update()
            )
            if run is None:
                return
            before = dict((run.data or {}).get("left") or {})
            after = {**before, **facts}
            if facts.get("asks") and not before.get("asks"):
                after["at"] = _when(datetime.now(UTC))
            run.data = {**(run.data or {}), "left": after}

    def accounts_being_tried(self) -> set[str]:
        with self.sessions() as session:
            return {
                str(account_id)
                for account_id in session.scalars(
                    select(SandboxRun.account_id).where(
                        SandboxRun.kind == "account_check",
                        SandboxRun.state.in_(ACTIVE),
                        SandboxRun.account_id.is_not(None),
                    )
                )
            }

    def account_in_use(self, account_id: UUID) -> bool:
        """Whether a sandbox is working with the account, or a trial of it is under way."""
        with self.sessions() as session:
            running = session.scalar(
                select(func.count())
                .select_from(SandboxStep)
                .where(SandboxStep.account_id == account_id, SandboxStep.state == "running")
            )
            trying = session.scalar(
                select(func.count())
                .select_from(SandboxRun)
                .where(SandboxRun.account_id == account_id, SandboxRun.state.in_(ACTIVE))
            )
            return bool(running or trying)

    def listing(
        self,
        *,
        limit: int = 50,
        state: str | None = None,
        project: str | None = None,
        conversation: bool = False,
    ) -> dict[str, Any]:
        """Runs, newest first. The supervisor's turns are a conversation, not work: they
        are listed only when asked for."""
        query = select(SandboxRun).order_by(SandboxRun.created_at.desc())
        query = query.where(
            SandboxRun.kind == CONVERSATION if conversation else SandboxRun.kind.not_in(NOT_WORK)
        )
        if state is not None:
            query = query.where(SandboxRun.state == state)
        if project is not None:
            query = query.join(ProjectRecord, SandboxRun.project_id == ProjectRecord.id).where(
                ProjectRecord.name == project
            )
        with self.sessions() as session:
            runs = session.scalars(query.limit(max(1, min(limit, 200)))).all()
            used = usage_of(session, [run.id for run in runs])
            return {
                "items": [{**_run_row(run), "usage": used.get(run.id)} for run in runs],
                "total": len(runs),
            }

    def under_way(self, *, limit: int = 50) -> dict[str, Any]:
        """The runs that have not ended, newest first: waiting to start, at work, or
        waiting for the administrator. ``total`` counts them all, also past the limit."""
        open_states = ("queued", "running", "waiting")
        where = (SandboxRun.kind.not_in(NOT_WORK), SandboxRun.state.in_(open_states))
        with self.sessions() as session:
            runs = session.scalars(
                select(SandboxRun)
                .where(*where)
                .order_by(SandboxRun.created_at.desc())
                .limit(max(1, min(limit, 200)))
            ).all()
            total = session.scalar(select(func.count()).select_from(SandboxRun).where(*where))
            return {"items": [_run_row(run) for run in runs], "total": int(total or 0)}

    def get(self, run_id: UUID) -> dict[str, Any]:
        with self.sessions() as session:
            run = session.get(SandboxRun, run_id)
            if run is None:
                raise ProjectNotFound(str(run_id))
            steps = session.scalars(
                select(SandboxStep)
                .where(SandboxStep.run_id == run.id)
                .order_by(SandboxStep.position)
            ).all()
            return {
                **_run_row(run),
                "usage": usage_of(session, [run.id]).get(run.id),
                "steps": [_step_row(step, with_log=True) for step in steps],
            }

    def flow_of(self, run_id: UUID) -> dict[str, Any]:
        """The flow the run follows, as the document of the version it started with: what
        its page draws the run on."""
        with self.sessions() as session:
            run = session.get(SandboxRun, run_id)
            if run is None:
                raise ProjectNotFound(str(run_id))
            data = run.data or {}
            said = data.get("flow") or {}
            key = str(said.get("key") or FLOW_OF_KIND.get(run.kind) or "")
            version = int(said.get("version") or 0)
            carried = data.get("flow_document")
            if isinstance(carried, dict):
                # A run of the evaluation lab carries the flow it tries.
                return {"key": key, "version": version, "document": carried}
            if version:
                row = session.scalar(
                    select(FlowVersion.document).where(
                        FlowVersion.flow_key == key, FlowVersion.version == version
                    )
                )
                if isinstance(row, dict):
                    return {"key": key, "version": version, "document": row}
            if key in BUILTIN:
                return {"key": key, "version": 0, "document": BUILTIN[key].as_dict()}
            raise ProjectNotFound(str(run_id))

    def remove(self, run_id: UUID) -> dict[str, Any]:
        """Delete a run that has ended, with its steps, their logs and the batches it
        asked in. What it used no longer counts in any total. What it left outside the
        platform stays: a pull request, a branch, the items it proposed."""
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SandboxRun).where(SandboxRun.id == run_id).with_for_update()
            )
            if run is None or run.kind in NOT_WORK:
                raise ProjectNotFound(str(run_id))
            if run.state not in FINISHED:
                raise ProjectConflict("The run has not ended: stop it first, then delete it")
            gone = _run_row(run)
            delete_runs(session, [run.id])
            return gone

    def remove_ended(self, *, project: str | None = None, days: int = 0) -> dict[str, Any]:
        """Delete every run that ended at least ``days`` days ago, of one project or of
        all. Returns how many went."""
        before = datetime.now(UTC) - timedelta(days=max(0, min(days, 3650)))
        query = select(SandboxRun.id).where(
            SandboxRun.kind.not_in(NOT_WORK),
            SandboxRun.state.in_(FINISHED),
            func.coalesce(SandboxRun.finished_at, SandboxRun.updated_at) <= before,
        )
        if project is not None:
            query = query.join(ProjectRecord, SandboxRun.project_id == ProjectRecord.id).where(
                ProjectRecord.name == project
            )
        with self.sessions.begin() as session:
            run_ids = list(session.scalars(query))
            delete_runs(session, run_ids)
        return {"removed": len(run_ids), "project": project, "days": days}

    def request_cancel(self, run_id: UUID) -> dict[str, Any]:
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SandboxRun).where(SandboxRun.id == run_id).with_for_update()
            )
            if run is None:
                raise ProjectNotFound(str(run_id))
            if run.state in FINISHED:
                raise ProjectConflict("The run has already ended")
            run.cancel_requested = True
            session.flush()
            return _run_row(run)

    # --- the launcher --------------------------------------------------------------------

    def work_of(self, run_id: UUID) -> StepWork | None:
        """The same for one run: where it stands now, or None when it is finished or
        waits for the administrator."""
        with self.sessions() as session:
            run = session.get(SandboxRun, run_id)
            if run is None or run.state not in ("queued", "running"):
                return None
            found = self._work(session, [run])
        return found[0] if found else None

    def work(self) -> list[StepWork]:
        """For every run that is not finished, its first step that is not finished either:
        those the administrator waits for as they talk first, as in the line of calls,
        then those put in front, then the oldest. A run with no such
        step is returned with state ``done``."""
        with self.sessions() as session:
            runs = session.scalars(
                select(SandboxRun)
                .where(SandboxRun.state.in_(("queued", "running")))
                .order_by(SandboxRun.created_at)
            ).all()
            # What is put in front goes before in the line of calls, and it takes the next
            # free sandbox as well: a step of ten seconds of such a run waited 26 minutes.
            front = set(
                session.scalars(select(ModelCallMark.run_id).where(ModelCallMark.mark == "front"))
            )
            # An answer of the supervisor takes minutes, and every step of the older runs
            # went before it: on 2 January it found no sandbox while five runs were at work.
            return self._work(
                session,
                sorted(
                    runs,
                    key=lambda run: (calls.class_of("", run.kind) != "now", run.id not in front),
                ),
            )

    @staticmethod
    def _work(session: Session, runs: list[SandboxRun]) -> list[StepWork]:
        found: list[StepWork] = []
        if True:
            for run in runs:
                step = session.scalar(
                    select(SandboxStep)
                    .where(
                        SandboxStep.run_id == run.id,
                        SandboxStep.state.in_(("pending", "running")),
                    )
                    .order_by(SandboxStep.position)
                    .limit(1)
                )
                if step is None:
                    last = session.scalar(
                        select(SandboxStep)
                        .where(SandboxStep.run_id == run.id)
                        .order_by(SandboxStep.position.desc())
                        .limit(1)
                    )
                    if last is None:
                        continue
                    step, state = last, "done"
                else:
                    state = step.state
                project = session.get(ProjectRecord, run.project_id) if run.project_id else None
                found.append(
                    StepWork(
                        namespace=project.cluster_namespace if project is not None else None,
                        run_id=run.id,
                        run_kind=run.kind,
                        run_data=dict(run.data or {}),
                        cancel_requested=run.cancel_requested,
                        step_id=step.id,
                        name=step.name,
                        position=step.position,
                        state=state,
                        provider=step.provider,
                        account_id=step.account_id,
                        pod_name=step.pod_name,
                        attempt=step.attempt,
                        started_at=step.started_at,
                        input=dict(step.input or {}),
                    )
                )
        return found

    def lease(self, step_id: UUID, model: str | None = None) -> Lease | None:
        """An account for the step, or None when none is free right now.

        A step that names its account (trying an account) gets that one, whatever state it
        is in. Otherwise the least recently used account of the step's provider that is
        signed in, not paused, not limited and below its limit of sandboxes. ``model`` is
        the one the step's flow will start it with, when the flow said.
        """
        now = datetime.now(UTC)
        held_back: str | None = None
        with self.sessions.begin() as session:
            step = session.get(SandboxStep, step_id)
            if step is None or step.provider is None:
                return None
            if step.state == "pending" and step.started_at is None:
                # A step that asks again never began with the account it was given
                # last: that call goes back to the line, in its place (17 December: a
                # supervisor turn given codex two seconds before the line was emptied
                # did not start, and its call stayed out with the account).
                calls.quietly(session, calls.step_back, step)
            # Its ticket: it waits for an account from the first time it asks for one.
            asking = session.get(SandboxRun, step.run_id)
            wanted_model = model if model is not None else _wanted_model(step, asking)
            calls.quietly(session, calls.step_waits, step, asking, wanted_model)
            if calls.draining(session):
                # The line is being emptied: nothing new is sent. It keeps its place.
                return None
            # A step may name the providers it accepts, most wanted first, and an account
            # it would rather have.
            preferred = str((step.input or {}).get("prefer_account") or "")
            accounts = _accounts_of(step)
            # An account that is the supervisor's own is given to no other work.
            run = session.get(SandboxRun, step.run_id)
            latest = session.scalar(
                select(SupervisorDefinition)
                .where(
                    or_(
                        SupervisorDefinition.state.is_(None),
                        SupervisorDefinition.state == "in_force",
                    )
                )
                .order_by(SupervisorDefinition.version.desc())
                .limit(1)
            )
            reserved = (
                latest.account_id
                if latest is not None
                and latest.exclusive
                and (run is None or run.kind not in (CONVERSATION, CASE))
                else None
            )
            using = (
                select(SandboxStep.account_id, func.count().label("running"))
                .where(SandboxStep.state == "running", SandboxStep.account_id.is_not(None))
                .group_by(SandboxStep.account_id)
                .subquery()
            )
            query = (
                select(ProviderAccount, func.coalesce(using.c.running, 0))
                .outerjoin(using, using.c.account_id == ProviderAccount.id)
                .where(
                    ProviderAccount.archived_at.is_(None),
                    ProviderAccount.credential_generation > 0,
                )
                .order_by(ProviderAccount.last_used_at.is_not(None), ProviderAccount.last_used_at)
                .with_for_update(of=ProviderAccount)
            )
            if step.account_id is not None:
                query = query.where(ProviderAccount.id == step.account_id)
            else:
                query = query.where(ProviderAccount.provider.in_(accounts))
            candidates = sorted(
                session.execute(query).all(),
                key=lambda row: (
                    str(row[0].id) != preferred,
                    accounts.index(row[0].provider) if row[0].provider in accounts else 0,
                ),
            )
            spent = _spent_accounts(session, now)
            # An account given to a call a moment ago is taken, though its sandbox
            # has not started yet.
            given = calls.given(session, step)
            # The subscriptions that could take the step but for being busy: their key
            # does not stand in for them.
            open_clients: set[str] = set()
            for account, running in candidates:
                stands_for = _fallback_of(step, account.provider)
                if step.account_id is None and stands_for in open_clients:
                    continue
                if account.id in spent:
                    # Its budget of steps for a day is used up: no step gets it, not even
                    # one that names it.
                    continue
                if step.account_id is None:
                    if reserved is not None and account.id == reserved:
                        continue
                    limited = (
                        account.state == "limited"
                        and account.limited_until is not None
                        and _aware(account.limited_until) > now
                    ) or calls.model_closed_until(account, wanted_model, now) is not None
                    if account.paused or limited:
                        continue
                    if account.state not in ("unchecked", "ready", "limited"):
                        continue
                    open_clients.add(account.provider)
                if running + given.get(account.id, 0) >= account.max_concurrent:
                    continue
                # A model that has a lane of its own on the account waits for that lane
                # too: "this model, one at a time".
                if step.account_id is None and calls.model_lane_full(
                    session, account, wanted_model
                ):
                    continue
                # The line: an account that has room goes to the call that joined
                # first among those that would take it. A step that names its account
                # is the administrator trying it, and does not wait behind the work.
                if step.account_id is None and not calls.first_in_line(
                    session,
                    step,
                    account,
                    lambda other, found=account: (
                        found.provider in _accounts_of(other)
                        and other.account_id in (None, found.id)
                    ),
                    self._aside(now),
                ):
                    continue
                # Its turn: its call takes what it holds of the project's review tokens
                # now, not while it waited. Where the project has no room, it is not sent.
                try:
                    with session.begin_nested():
                        held_back = calls.hold_for_step(session, step, asking, wanted_model)
                except Exception as error:  # noqa: BLE001 - a ticket never stops its call
                    LOG.warning("model_call_hold_failed", error=str(error)[:300])
                    held_back = None
                if held_back == calls.NOT_YET:
                    # What a call that just came back held is being counted: the step
                    # asks again on the next pass, and keeps its place.
                    return None
                if held_back is not None:
                    break
                # Its ticket says that it is out, with which account, before it is: a
                # step whose ticket cannot be written is given no account. No call goes
                # to a model without one. It asks again on the next pass.
                if not calls.quietly(session, calls.step_sent, step, asking, wanted_model, account):
                    return None
                step.account_id = account.id
                # The step is the client's, whoever pays: what works in the sandbox is
                # Claude Code or Codex, and the rules go by whose model that is.
                client = CLIENT_OF.get(
                    account.provider, FAMILY_OF.get(account.provider, account.provider)
                )
                step.provider = client
                account.last_used_at = now
                session.flush()
                return Lease(
                    account.id,
                    client,
                    account.credential_generation,
                    api=account.provider if account.provider in API_KEYS else None,
                )
        if held_back is not None:
            # Said after what is short was written with the project's tokens.
            raise LeaseHeld(held_back)
        return None

    def _aside(self, now: datetime) -> set[UUID]:
        """The steps that let others pass: the cluster has no room for them, and not
        for longer than they put up with."""
        return {step for step, since in self._no_room.items() if now - since < ROOM_PATIENCE}

    def no_room(self, step_id: UUID, *, named: bool) -> None:
        """The step was given an account and the cluster has no room for its sandbox. It
        gives the account back, so that a smaller step can work meanwhile, and tries
        again at every pass. After ``ROOM_PATIENCE`` it keeps the account until it
        starts: small steps, one after the other, do not hold a large one up for ever.
        ``named``: the step named its account before it was given it, and still does.

        24 December: a task that needs four processors waited with a lane of the
        subscription, two processors stood free, and three reviews that would have
        fitted waited behind it for half an hour."""
        now = datetime.now(UTC)
        if now - self._no_room.setdefault(step_id, now) >= ROOM_PATIENCE:
            return
        with self.sessions.begin() as session:
            step = session.get(SandboxStep, step_id)
            if step is None or step.state != "pending":
                return
            calls.quietly(session, calls.step_back, step)
            if not named:
                step.account_id = None

    def line_emptied(self) -> bool:
        """Whether the line of calls is being emptied: no step is given an account."""
        with self.sessions() as session:
            return calls.draining(session)

    def paid_by_key(
        self, step_id: UUID, used: dict[str, Any], client_cost: float | None = None
    ) -> dict[str, Any]:
        """Record API usage at the client estimate or the account's model price.

        Keep a subscription client's estimate available for the project chart separately
        from the run's API spend.
        """
        with self.sessions() as session:
            step = session.get(SandboxStep, step_id)
            account = (
                session.get(ProviderAccount, step.account_id)
                if step is not None and step.account_id is not None
                else None
            )
            if step is None or account is None or account.provider not in API_KEYS:
                # A subscription client's metered equivalent can estimate project usage.
                # Its ordinary per-token spending and budget accounting stay separate.
                return {**used, "client_cost": client_cost} if client_cost is not None else used
            paid = {**used, "provider": account.provider, "account": account.name}
            cost = client_cost
            if cost is None:
                model = str(((step.input or {}).get("model") or {}).get("model") or "")
                cost = cost_of(account.prices, model, used) if model else None
            if cost is not None:
                paid["cost"] = cost
            return paid

    def step_started(self, step_id: UUID, pod_name: str | None) -> None:
        """The step is under way: in the sandbox of that name, or, for a step that asks
        a model, without one."""
        now = datetime.now(UTC)
        with self.sessions.begin() as session:
            step = session.get(SandboxStep, step_id)
            if step is None:
                return
            first = step.started_at is None
            self._no_room.pop(step_id, None)
            step.state = "running"
            step.pod_name = pod_name
            step.attempt += 1
            step.started_at = now
            step.detail = None
            run = session.get(SandboxRun, step.run_id)
            if run is not None and run.state == "queued":
                run.state = "running"
                run.started_at = now
            if first:
                _event(
                    session,
                    run,
                    "began",
                    step=step,
                    facts={"round": (step.input or {}).get("round")},
                )
                # What was changed for this task holds from here: said on the run's page.
                for made in session.scalars(
                    select(RunAmendment).where(
                        RunAmendment.run_id == step.run_id,
                        RunAmendment.kind.in_((amend.SET, amend.BEFORE)),
                        RunAmendment.used_at.is_(None),
                        RunAmendment.taken_back_at.is_(None),
                    )
                ):
                    named = (made.value or {}).get("id") if made.kind == amend.BEFORE else made.step
                    if named == step.name:
                        made.used_position, made.used_at = step.position, now

    def step_again(self, step_id: UUID, detail: str, *, forgiven: bool) -> None:
        """A step that asks a model goes back to waiting: it is asked again on a later
        pass. A wait for an account is not counted as a try."""
        with self.sessions.begin() as session:
            step = session.get(SandboxStep, step_id)
            if step is None or step.state != "running":
                return
            step.state = "pending"
            step.detail = detail[:600]
            if forgiven and step.attempt > 0:
                step.attempt -= 1
            calls.quietly(session, calls.step_back, step)

    def why_no_account(self, step_id: UUID, model: str | None = None) -> str:
        """Why no account of the step's providers takes it now, account by account: what
        a step that waits says, so that whoever reads it sees a limit, a pause or a full
        account, and not only that it waits (17 December: the supervisor, told only that
        reviews waited for an account "signed in and free", asked the administrator to
        find out why; the subscription refused its default model until a time it said)."""
        now = datetime.now(UTC)
        with self.sessions() as session:
            step = session.get(SandboxStep, step_id)
            if step is None:
                return ""
            wanted_model = (
                model
                if model is not None
                else _wanted_model(step, session.get(SandboxRun, step.run_id))
            )
            running: dict[UUID, int] = {
                account_id: int(count)
                for account_id, count in session.execute(
                    select(SandboxStep.account_id, func.count())
                    .where(SandboxStep.state == "running", SandboxStep.account_id.is_not(None))
                    .group_by(SandboxStep.account_id)
                ).all()
                if account_id is not None
            }
            spent = _spent_accounts(session, now)
            said = []
            for account in session.scalars(
                select(ProviderAccount)
                .where(
                    ProviderAccount.archived_at.is_(None),
                    ProviderAccount.credential_generation > 0,
                    ProviderAccount.provider.in_(_accounts_of(step)),
                )
                .order_by(ProviderAccount.name)
            ):
                stands_for = _fallback_of(step, account.provider)
                closed = calls.model_closed_until(account, wanted_model, now)
                model = f"its {wanted_model} model" if wanted_model else "its default model"
                if account.paused:
                    why = "paused"
                elif account.id in spent:
                    why = "its budget of steps for the day is used up"
                elif (
                    account.state == "limited"
                    and account.limited_until is not None
                    and _aware(account.limited_until) > now
                ):
                    why = f"at its limit until {_aware(account.limited_until):%d %b %H:%M} UTC"
                elif closed is not None:
                    why = (
                        f"the provider refuses {model} until {closed:%d %b %H:%M} UTC "
                        "(a limit of that model; tried again then)"
                    )
                elif account.state not in ("unchecked", "ready", "limited"):
                    why = account.state_reason or account.state.replace("_", " ")
                elif running.get(account.id, 0) >= account.max_concurrent:
                    why = f"busy with {running.get(account.id, 0)} steps, its most at once"
                else:
                    why = "free, and given to a call that joined the line before"
                if stands_for is not None and why.startswith(("busy", "free")):
                    why = (
                        f"an API key, taken only while every {stands_for} subscription is at "
                        "its limit"
                    )
                said.append(f"{account.name}: {why}")
        return "; ".join(said) if said else "no account of this provider is signed in"

    def step_waiting(self, step_id: UUID, detail: str) -> None:
        with self.sessions.begin() as session:
            step = session.get(SandboxStep, step_id)
            if step is not None and step.detail != detail:
                step.detail = detail[:600]

    def step_log(self, step_id: UUID, log: str) -> None:
        with self.sessions.begin() as session:
            step = session.get(SandboxStep, step_id)
            if step is not None:
                step.log = log[-MAX_LOG_CHARACTERS:]

    def step_finished(
        self,
        step_id: UUID,
        *,
        state: str,
        outcome: str,
        detail: str | None,
        exit_code: int | None = None,
        output: dict[str, Any] | None = None,
        log: str | None = None,
        keep_account: bool = True,
    ) -> None:
        with self.sessions.begin() as session:
            step = session.get(SandboxStep, step_id)
            if step is None:
                return
            step.state = state
            step.outcome = outcome[:40]
            step.detail = detail[:600] if detail else None
            step.exit_code = exit_code
            step.output = output
            if log is not None:
                step.log = log[-MAX_LOG_CHARACTERS:]
            step.finished_at = datetime.now(UTC)
            calls.quietly(session, calls.step_ended, step, state, outcome)
            _event(
                session,
                session.get(SandboxRun, step.run_id),
                "ended",
                step=step,
                state=state,
                outcome=outcome,
                detail=detail,
                facts={
                    "round": (step.input or {}).get("round"),
                    # Which way the flow goes on from here: the step is recorded under a
                    # word of its own ("cloned"), the flow reads this one ("ok").
                    "went": (step.input or {}).get("went"),
                    "seconds": int((step.finished_at - _aware(step.started_at)).total_seconds())
                    if step.started_at is not None
                    else None,
                },
            )
            if not keep_account:
                step.account_id = None

    def run_finished(self, run_id: UUID, *, state: str, outcome: str, detail: str | None) -> None:
        with self.sessions.begin() as session:
            run = session.get(SandboxRun, run_id)
            if run is None or run.state in FINISHED:
                return
            run.state = state
            run.outcome = outcome[:40]
            run.detail = detail[:600] if detail else None
            run.finished_at = datetime.now(UTC)
            if run.started_at is None:
                run.started_at = run.finished_at
            _event(session, run, "finished", state=state, outcome=outcome, detail=detail)
            # Steps that never ran are not left looking as if they still might.
            for step in session.scalars(
                select(SandboxStep).where(
                    SandboxStep.run_id == run.id, SandboxStep.state.in_(("pending", "running"))
                )
            ):
                step.state = "cancelled" if state == "cancelled" else "skipped"
                step.finished_at = run.finished_at

    def add_step(
        self, run_id: UUID, *, name: str, provider: str | None, given: dict[str, Any] | None
    ) -> None:
        """Append the step that follows; a run's steps are decided as it goes."""
        with self.sessions.begin() as session:
            last = session.scalar(
                select(func.max(SandboxStep.position)).where(SandboxStep.run_id == run_id)
            )
            session.add(
                SandboxStep(
                    run_id=run_id,
                    position=(last or 0) + 1,
                    name=name,
                    state="pending",
                    provider=provider,
                    input=given,
                    attempt=0,
                )
            )

    def go_on(
        self,
        run_id: UUID,
        updates: dict[str, Any],
        *,
        name: str,
        provider: str | None,
        given: dict[str, Any] | None,
        outcome: str,
        detail: str | None,
    ) -> None:
        """The run goes on in a sandbox after a task the platform carried out: what that
        task left and the step that follows, written together, so that a run is never
        found with the one and without the other."""
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SandboxRun).where(SandboxRun.id == run_id).with_for_update()
            )
            if run is None or run.state in FINISHED or run.state == "waiting":
                return
            open_step = session.scalar(
                select(func.count())
                .select_from(SandboxStep)
                .where(SandboxStep.run_id == run_id, SandboxStep.state.in_(("pending", "running")))
            )
            if open_step:
                return  # written already, by a pass that was cut short after it
            if updates:
                run.data = {**(run.data or {}), **updates}
            run.state = "running"
            run.outcome = outcome[:40]
            run.detail = (detail or "")[:600] or None
            _event(session, run, "back", outcome=outcome, detail=detail, facts={"to": name})
            last = session.scalar(
                select(func.max(SandboxStep.position)).where(SandboxStep.run_id == run_id)
            )
            session.add(
                SandboxStep(
                    run_id=run_id,
                    position=(last or 0) + 1,
                    name=name,
                    state="pending",
                    provider=provider,
                    input=given,
                    attempt=0,
                )
            )

    def merge_data(self, run_id: UUID, updates: dict[str, Any]) -> None:
        with self.sessions.begin() as session:
            run = session.get(SandboxRun, run_id)
            if run is not None and updates:
                run.data = {**(run.data or {}), **updates}

    def run_progress(self, run_id: UUID, *, outcome: str, detail: str | None) -> None:
        """What a run that goes on by itself is doing now, for whoever looks at it."""
        with self.sessions.begin() as session:
            run = session.get(SandboxRun, run_id)
            if run is not None and run.state not in FINISHED and run.state != "waiting":
                if run.outcome != outcome[:40]:
                    # Where the run stands among the platform's own tasks changed: said
                    # once, not at every pass that asks GitHub or Argo CD again.
                    _event(
                        session,
                        run,
                        "progress",
                        outcome=outcome,
                        detail=detail,
                        facts={"at": (run.data or {}).get("at")},
                    )
                run.state = "running"
                run.outcome = outcome[:40]
                run.detail = (detail or "")[:600] or None

    def run_waiting(self, run_id: UUID, *, outcome: str, detail: str) -> None:
        """The run can go no further by itself: it waits for the administrator."""
        with self.sessions.begin() as session:
            run = session.get(SandboxRun, run_id)
            if run is not None and run.state not in FINISHED:
                if run.state != "waiting" or run.outcome != outcome[:40]:
                    _event(
                        session,
                        run,
                        "waits",
                        outcome=outcome,
                        detail=detail,
                        facts={"at": (run.data or {}).get("at")},
                    )
                run.state = "waiting"
                run.outcome = outcome[:40]
                run.detail = detail[:600]

    def decide(self, run_id: UUID, decision: str) -> dict[str, Any]:
        """The administrator's answer to a run that waits: publish its change, or discard it."""
        if decision not in ("publish", "discard"):
            raise ProjectInvalid("That is not a decision a run can take")
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SandboxRun).where(SandboxRun.id == run_id).with_for_update()
            )
            if run is None:
                raise ProjectNotFound(str(run_id))
            if run.state != "waiting":
                raise ProjectConflict("The run is not waiting for a decision")
            # Which question was answered goes with the answer: a word to publish is no
            # word to merge.
            asked = str(run.outcome or "")
            run.data = {**(run.data or {}), "decision": decision, "decided_at": asked}
            run.state = "running"
            _event(session, run, "decided", outcome=decision, facts={"asked": asked})
            if asked == "checks_passed":
                run.detail = (
                    "Merging the pull request."
                    if decision == "publish"
                    else "Leaving the pull request open."
                )
            else:
                run.detail = (
                    "Publishing the change." if decision == "publish" else "Discarding the change."
                )
            session.flush()
            return _run_row(run)

    # --- a run paused between its steps, and notes for the steps to come ----------------

    def pause(self, run_id: UUID, *, why: str, by: str) -> dict[str, Any]:
        """Hold a run of work at the end of its step: the step that is under way ends as
        it began, and nothing further of the run begins until it is let go on. Nothing
        is lost by it."""
        said = " ".join(str(why or "").split())[:600]
        if len(said) < 8:
            raise ProjectInvalid("Say why the run is paused")
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SandboxRun).where(SandboxRun.id == run_id).with_for_update()
            )
            if run is None:
                raise ProjectNotFound(str(run_id))
            if run.kind not in WORK_KINDS:
                raise ProjectInvalid("Only a run of work on a project can be paused")
            if run.state not in ("queued", "running"):
                raise ProjectConflict(f"The run is {run.state}: there is nothing to pause")
            if pause_of(run.data) is not None:
                raise ProjectConflict("The run is paused already")
            run.data = {
                **(run.data or {}),
                "pause": {"why": said, "by": by[:16], "at": _when(datetime.now(UTC))},
            }
            _event(session, run, "paused", detail=said, facts={"by": by[:16]})
            session.flush()
            return _run_row(run)

    def resume(self, run_id: UUID, *, by: str) -> dict[str, Any]:
        """Let a paused run go on."""
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SandboxRun).where(SandboxRun.id == run_id).with_for_update()
            )
            if run is None:
                raise ProjectNotFound(str(run_id))
            if pause_of(run.data) is None:
                raise ProjectConflict("The run is not paused")
            run.data = {key: value for key, value in (run.data or {}).items() if key != "pause"}
            _event(session, run, "went_on", facts={"by": by[:16]})
            self._back_to_its_writer(session, run)
            session.flush()
            return _run_row(run)

    def project_keeps(
        self, run_id: UUID, keys: list[str], *, why: str, own: dict[str, Any] | None = None
    ) -> list[str]:
        """The run's project keeps those names of the platform's list for its next runs,
        and with ``own`` the commands written for this run. Returns the names it did not
        keep before."""
        from engineering_control.dashboard.sandbox_additions import keep

        with self.sessions.begin() as session:
            run = session.get(SandboxRun, run_id)
            project = (
                session.get(ProjectRecord, run.project_id)
                if run is not None and run.project_id
                else None
            )
            if run is None or project is None or run.kind not in WORK_KINDS:
                return []
            return keep(project, keys, by="supervisor", why=why, run=str(run.id), own=own)

    # --- a run that failed is taken up again where it failed -----------------------------

    def keep_volume(self, run_id: UUID, *, hours: int) -> bool:
        """Note that the volume of a run that failed is kept for ``hours``, so that the
        run can be taken up again with what it had made. False where the run is not one
        that can be taken up: its volume is then let go as ever. One that ended over its
        time is kept too: it can be given more of it (25 December: #2292 lost a merge
        that was resolved and tested, with the reading of it still to come)."""
        if hours <= 0:
            return False
        with self.sessions.begin() as session:
            run = session.get(SandboxRun, run_id)
            if (
                run is None
                or run.kind not in WORK_KINDS
                or run.state != "failed"
                or (run.data or {}).get("evaluation")
            ):
                return False
            claim = workspace_claim(run.id)
            until = datetime.now(UTC) + timedelta(hours=hours)
            row = session.scalar(select(KeptVolume).where(KeptVolume.claim == claim))
            if row is None:
                session.add(KeptVolume(claim=claim, run_id=run.id, kept_until=until))
            else:
                row.run_id, row.kept_until = run.id, until
            return True

    def volumes_to_let_go(self, *, at_most: int) -> list[str]:
        """The kept volumes that are let go now: the ones whose time is up or whose run
        is no longer there, and the ones beyond ``at_most``. First of those go the runs
        that opened a pull request, then the oldest: what such a run made is on GitHub,
        and it can go on from there, while the other's work is nowhere else (2 January:
        three runs whose merged change only had no image yet pushed out three that
        waited for the administrator's word)."""
        now = datetime.now(UTC)
        go: list[str] = []
        with self.sessions.begin() as session:
            kept = 0
            rows = [
                (row, session.get(SandboxRun, row.run_id))
                for row in session.scalars(
                    select(KeptVolume).order_by(KeptVolume.kept_until.desc())
                )
            ]
            # Sorting keeps the order of those that are alike: the newest first.
            rows.sort(key=lambda pair: bool(pair[1] and (pair[1].data or {}).get("pull_request")))
            for row, run in rows:
                if run is not None and run.state not in FINISHED:
                    # The run goes on with its volume: it is not a kept one any more.
                    session.delete(row)
                elif (
                    run is None
                    or run.state != "failed"
                    or _aware(row.kept_until) <= now
                    or kept >= at_most
                ):
                    go.append(row.claim)
                else:
                    kept += 1
        return go

    def volume_let_go(self, claim: str) -> None:
        with self.sessions.begin() as session:
            for row in session.scalars(select(KeptVolume).where(KeptVolume.claim == claim)):
                session.delete(row)

    def _spent_still(self, session: Session, run: SandboxRun) -> bool:
        """Whether a run that ended over what its flow allows would end so again at
        once. Counted as it would be counted when it is taken up: without the time it
        lay failed, and without the time it waited for the administrator."""
        started = self._started_with(session, run)
        if started is None:
            return True
        try:
            # With what was changed for the run: it may have been given more time.
            started = amend.apply(
                started, [_note_row(row) for row in self._amendments(session, run.id)]
            )
        except amend.Refused:
            return True
        minutes = flow_budget("minutes", started.budgets)
        ended = _aware(run.finished_at) if run.finished_at else datetime.now(UTC)
        if minutes is not None and self._minutes(session, run, ended) > minutes:
            return True
        used = session.scalars(
            select(SandboxStep.usage).where(
                SandboxStep.run_id == run.id, SandboxStep.usage.is_not(None)
            )
        ).all()
        tokens = flow_budget("tokens", started.budgets)
        if tokens is not None and sum(int((e or {}).get("tokens") or 0) for e in used) > tokens:
            return True
        dollars = flow_budget("dollars", started.budgets)
        if dollars is not None:
            cost = 0.0
            for entry in used:
                try:
                    cost += float((entry or {}).get("cost") or 0)
                except (TypeError, ValueError):
                    continue
            if cost > dollars:
                return True
        return False

    def _taking_up(self, session: Session, run: SandboxRun) -> dict[str, Any]:
        """Whether a run that failed can be taken up again where it failed: at which
        task, until when its volume is kept, and why not where it cannot."""
        no = {
            "can": False,
            "why_not": None,
            "at": None,
            "until": None,
            "times": 0,
            "or_at": None,
            "at_pull_request": False,
        }
        if run.kind not in WORK_KINDS or run.state != "failed":
            return no
        data = run.data or {}
        last = session.scalar(
            select(SandboxStep)
            .where(SandboxStep.run_id == run.id)
            .order_by(SandboxStep.position.desc())
            .limit(1)
        )
        failed = last if last is not None and last.state == "failed" else None
        # A step that failed, or the task of the platform's own the run stood at.
        where = failed.name if failed is not None else (str(data["at"]) if data.get("at") else None)
        kept = session.scalar(select(KeptVolume).where(KeptVolume.run_id == run.id))
        until = (
            kept.kept_until
            if kept is not None and _aware(kept.kept_until) > datetime.now(UTC)
            else None
        )
        # The task that follows the run's pull request, where it opened one: nothing
        # there needs what the run had made, and GitHub is read afresh.
        pulled = self._follows_pull_request(session, run)
        why_not = None
        if data.get("evaluation"):
            why_not = "A run of the Lab is tried again as a case of its evaluation."
        elif run.outcome in NOT_TAKEN_UP and self._spent_still(session, run):
            why_not = (
                f"It would end the same way: {NOT_TAKEN_UP[str(run.outcome)]}. Give it "
                "more time if that is what ran out, or start the work again."
            )
        elif where is None:
            why_not = "The run did not fail at a task it can be taken up at."
        elif failed is not None and until is None and pulled is not None:
            # What it had made is gone, and its pull request is not: it goes on there.
            where, failed = pulled, None
        elif failed is not None and until is None:
            why_not = (
                "What the run had made was let go: the volume of a run that failed is "
                "kept for a while, not for good. Start the work again."
            )
        return {
            "can": why_not is None,
            "why_not": why_not,
            "at": where,
            "until": _when(until),
            "times": int(data.get("taken_up") or 0),
            # Where the run can be taken up at its pull request instead of at the step
            # that failed: the task that follows the pull request.
            "or_at": pulled if why_not is None and pulled and pulled != where else None,
            # Whether "at" is itself that task: the run goes on at its pull request.
            "at_pull_request": bool(why_not is None and pulled and pulled == where),
        }

    def _follows_pull_request(self, session: Session, run: SandboxRun) -> str | None:
        """The task of the run's flow that follows the pull request the run opened: the
        one that waits for GitHub's checks, or, once the pull request is merged, the one
        that brings the merge to staging. None where the run opened none."""
        pull = (run.data or {}).get("pull_request") or {}
        if not isinstance(pull.get("number"), int):
            return None
        started = self._started_with(session, run)
        if started is None:
            return None
        try:
            current = amend.apply(
                started, [_note_row(row) for row in self._amendments(session, run.id)]
            )
        except Exception:  # noqa: BLE001 - a flow that cannot be read is followed nowhere
            return None
        wanted = "deploy.argocd" if pull.get("merged") else "github.checks"
        return next((node.id for node in current.nodes if node.task == wanted), None)

    def taking_up(self, run_id: UUID) -> dict[str, Any]:
        with self.sessions() as session:
            run = session.get(SandboxRun, run_id)
            if run is None:
                raise ProjectNotFound(str(run_id))
            return self._taking_up(session, run)

    def take_up(
        self,
        run_id: UUID,
        *,
        by: str,
        held: bool = False,
        first: dict[str, Any] | None = None,
        why: str | None = None,
        at_pull_request: bool = False,
        rounds: int | None = None,
        held_by: str | None = None,
    ) -> dict[str, Any]:
        """Take a run that failed up again at the task it failed at, with everything it
        had: its volume, what its steps left, what was changed for it. The step that
        failed is taken again as it was given; a task of the platform's own is carried
        out again from where the run stood, and reads GitHub and staging afresh.
        ``held``: the run is paused as it is taken up, so that a note, a change or
        something for its sandbox can be given it before the step begins; it goes on
        when it is let go on. ``first``: what is added to the run's sandbox before the
        step that failed (the settings of the task "Add to the sandbox"): the task that
        adds it runs first, then the step. ``at_pull_request``: the run is taken up at
        the task that follows its pull request, whatever step failed after it.
        ``rounds``: the rounds of correction the run has from here on, for one whose
        rounds ran out: it goes on with its change, in the round it was in."""
        if first and at_pull_request:
            raise ProjectInvalid(
                "Nothing can be added to a sandbox there: at its pull request the run "
                "begins with a task the platform carries out itself, in no sandbox. Take "
                "it up again without additions."
            )
        if first:
            try:
                provide.wanted(first)
            except provide.Unknown as unknown:
                raise ProjectInvalid(str(unknown)) from unknown
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SandboxRun).where(SandboxRun.id == run_id).with_for_update()
            )
            if run is None:
                raise ProjectNotFound(str(run_id))
            if run.kind not in WORK_KINDS:
                raise ProjectInvalid("Only a run of work on a project can be taken up again")
            if run.state != "failed":
                raise ProjectConflict(f"The run is {run.state}, not failed")
            stands = self._taking_up(session, run)
            if not stands["can"]:
                raise ProjectConflict(str(stands["why_not"]))
            pulled = self._follows_pull_request(session, run)
            if at_pull_request:
                if pulled is None:
                    raise ProjectConflict("The run opened no pull request to be taken up at")
                stands = {**stands, "at": pulled}
            project = session.get(ProjectRecord, run.project_id) if run.project_id else None
            if project is not None and (refusal := paused_refusal(project)):
                raise ProjectConflict(refusal)
            last = session.scalar(
                select(SandboxStep)
                .where(SandboxStep.run_id == run.id)
                .order_by(SandboxStep.position.desc())
                .limit(1)
            )
            begins = last.name if last is not None and last.state == "failed" else None
            if pulled is not None and stands["at"] == pulled:
                # At its pull request: no step is taken again, the platform's task is.
                begins = None
            moved = False
            if begins is not None:
                # The step failed at a task the run's flow no longer has (the change that
                # put it in was taken back): it is taken up at the task in its place.
                started = self._started_with(session, run)
                if started is not None:
                    current = amend.apply(
                        started, [_note_row(row) for row in self._amendments(session, run.id)]
                    )
                    if current.node(begins) is None:
                        instead = self._in_place_of(session, run, started, current, begins)
                        if instead is None:
                            raise ProjectConflict(
                                f"The run failed at {begins}, which its flow no longer has, "
                                "and no task stands in its place: start the work again."
                            )
                        begins, moved = instead, True
                        stands = {**stands, "at": instead}
            if first and begins is None:
                raise ProjectInvalid(
                    f"Nothing can be added to a sandbox there: the run stopped at "
                    f"{stands['at'] or 'a task of the platform'}, which the platform "
                    "carries out itself, in no sandbox. Take it up again without "
                    "additions; what a later step lacks is added when that step shows it."
                )
            if not first and begins is not None and last is not None:
                # Nobody named anything, and the way the step failed shows what its
                # sandbox lacks: the platform adds it first, as it would have by itself.
                first = provide.first_shown(last.detail, run.data)
            # The time it lay failed is not time it was under way: what its flow allows
            # is counted without it.
            lay = (
                max(0.0, (datetime.now(UTC) - _aware(run.finished_at)).total_seconds())
                if run.finished_at
                else 0.0
            )
            # From here on the run is under way again; what is refused below undoes it.
            run.state, run.finished_at, run.cancel_requested = "running", None, False
            anew = self._flow_anew(session, run, str(begins or stands["at"] or ""))
            if first and last is not None:
                started = self._started_with(session, run)
                if started is None:
                    raise ProjectConflict("The flow this run follows cannot be read")
                current = amend.apply(
                    started, [_note_row(row) for row in self._amendments(session, run.id)]
                )
                number = 1
                while current.node(f"provide-{number}") is not None:
                    number += 1
                begins = f"provide-{number}"
                self._amend(
                    session,
                    run,
                    kind=amend.BEFORE,
                    step=last.name,
                    value={"id": begins, "task": provide.TASK, "with": dict(first)},
                    by=by,
                    reason=" ".join(str(why or "").split())[:600]
                    or f"Given to the run as it was taken up again at {last.name}.",
                )
            if last is not None and begins is not None:
                provider = None if first or moved else last.provider
                if provider is None and not first:
                    # The task that failed had none, or another stands in its place now:
                    # an agent's task cannot begin without a subscription.
                    follows = self._started_with(session, run)
                    if follows is not None:
                        amended = [_note_row(row) for row in self._amendments(session, run.id)]
                        follows = amend.apply(follows, amended)
                        provider = self._provider_at(run, follows, begins)
                session.add(
                    SandboxStep(
                        run_id=run.id,
                        position=last.position + 1,
                        name=begins,
                        state="pending",
                        provider=provider,
                        input={
                            key: value
                            for key, value in (last.input or {}).items()
                            if key not in OF_ITS_GOING
                        },
                        attempt=0,
                    )
                )
            # The volume is the run's again: it is let go when the run ends, as ever.
            for row in session.scalars(select(KeptVolume).where(KeptVolume.run_id == run.id)):
                session.delete(row)
            said = f"Taken up again at {stands['at']} by the {by[:16]}."
            if first:
                said += f" {begins} adds to its sandbox first."
            if anew:
                said += (
                    " It follows its flow as the platform has it now, with what was changed for it."
                )
            data = {key: value for key, value in (run.data or {}).items() if key != "pause"}
            if begins is None:
                # A task of the platform's own: what it kept of GitHub and of staging is
                # read anew, and the time it is given starts anew.
                if stands["at"] == pulled:
                    data["at"] = pulled
                data.pop("checks", None)
                deployment = data.get("deployment") or {}
                if deployment and deployment.get("result") != "deployed":
                    data.pop("deployment", None)
            if by != "platform":
                # Whoever takes it up by hand starts the platform's own count anew.
                data.pop("left", None)
            if by != "platform" and run.outcome == "conflicts":
                # Its updates are used up, and as it stood it would only end the same
                # way: taken up by hand it has one more, within the platform's ceiling.
                made = catalogue.updates_made(data)
                if 0 < made < catalogue.UPDATE_ROUNDS_CEILING:
                    data["update_rounds"] = made + 1
                    said += " Its pull request may be brought up to date once more."
            if rounds is not None:
                data["max_rounds"] = int(rounds)
                said += f" It has {deliver.rounds_of(data)} rounds of correction."
            if held:
                said += " It is held until it is let go on."
                data["pause"] = {
                    "why": f"Taken up again at {stands['at']} and held, to be changed first.",
                    "by": (held_by or by)[:16],
                    "at": _when(datetime.now(UTC)),
                }
            run.data = {
                **data,
                "taken_up": int(data.get("taken_up") or 0) + 1,
                "lay_failed": round(float(data.get("lay_failed") or 0) + lay, 1),
            }
            run.outcome, run.detail = "taken_up", said
            _event(
                session,
                run,
                "taken_up",
                detail=said,
                facts={"by": by[:16], "at": stands["at"], "held": held},
            )
            # Where the run is an item of a queue, the queue follows it again.
            for entry in session.scalars(
                select(WorkQueueEntry).where(
                    WorkQueueEntry.run_id == run.id, WorkQueueEntry.state == "failed"
                )
            ):
                entry.state, entry.detail = "running", "Taken up again"
                queue = session.get(WorkQueue, entry.queue_id)
                if queue is not None and queue.state == "finished":
                    # It has nothing else to start, and finishes again with this run.
                    queue.state, queue.finished_at = "running", None
            session.flush()
            at = stands["at"]
            if not held:
                at = self._back_to_its_writer(session, run) or at
            return {**_run_row(run), "at": at}

    def _back_to_its_writer(self, session: Session, run: SandboxRun) -> str | None:
        """A run whose judge asked for changes, and which ended there because its rounds
        were used up, goes on with the change that was asked for when it has rounds
        again: the same code is not judged a second time (2 January: falcone-workflow
        #492, taken up so, had its review asked once more; the second reader passed the
        code as it stood, and it was merged with the fault the first one had found).
        A note for the judge says that its judgement is to be made anew: then it is.
        Without a round left, and without a note, there is nothing to go on with.
        Returns the task the run goes back to."""
        steps = list(
            session.scalars(
                select(SandboxStep)
                .where(SandboxStep.run_id == run.id)
                .order_by(SandboxStep.position.desc())
                .limit(2)
            )
        )
        if len(steps) < 2:
            return None
        step, judged = steps
        if (step.state, step.name) != ("pending", judged.name) or (
            judged.state,
            judged.outcome,
        ) != ("failed", "changes_requested"):
            return None
        noted = session.scalar(
            select(RunAmendment.id)
            .where(
                RunAmendment.run_id == run.id,
                RunAmendment.kind == "note",
                RunAmendment.step == step.name,
                RunAmendment.used_at.is_(None),
                RunAmendment.taken_back_at.is_(None),
            )
            .limit(1)
        )
        started = self._started_with(session, run)
        if noted is not None or started is None:
            return None
        document = amend.apply(
            started, [_note_row(row) for row in self._amendments(session, run.id)]
        )
        node = document.node(step.name)
        if node is None or not node.next.get("changes"):
            return None
        data, given = dict(run.data or {}), dict(step.input or {})
        to = routing.follow(
            document,
            node,
            "changes",
            seen=[*(given.get("seen") or [])],
            each=dict(given.get("each") or {}),
            round_number=int(given.get("round") or 1),
            known=data,
            rounds=routing.rounds_allowed(document, data),
            loops=dict(given.get("loops") or {}),
        )
        if to.kind == "last_round":
            raise ProjectConflict(
                f"{step.name} asked for changes, and the run has no round left to make them "
                "in: the same code would only be judged again. Give the run more rounds, or "
                f"write a note for {step.name} that says what it is to judge differently."
            )
        following = document.node(str(to.target)) if to.kind == "sandbox" else None
        if following is None:
            return None
        findings = (judged.output or {}).get("findings") or []
        step.name = following.id
        step.provider = routing.provider_for(following, data.get("ran") or {}, again=to.again)
        step.input = {
            "findings": [found for found in findings if isinstance(found, dict)],
            "round": to.round,
            "seen": list(to.seen),
            **({"loops": to.loops} if to.loops else {}),
            **({"each": to.each} if to.each else {}),
            **(
                {"paid": str(following.params["paid"])}
                if TASKS[following.task].account
                and following.params.get("paid") in catalogue.PAID_BY_KEY
                else {}
            ),
        }
        data["went"] = to.went(data.get("went"), node.id, "changes")
        sent = data.get("send_back")
        if isinstance(sent, dict) and sent.get("to") == following.id:
            # It was told to go back to where it goes now. Kept, it would be sent there
            # once more when that step has ended, as one more round (2 January: falcone
            # #2525 ended so right after its last correction, which nobody had read).
            data["send_back"] = None
            with contextlib.suppress(ValueError):
                row = session.get(RunAmendment, UUID(str(sent.get("amendment") or "")))
                if row is not None and row.run_id == run.id and row.used_at is None:
                    row.used_at, row.used_position = datetime.now(UTC), judged.position
        run.data = data
        said = f"It goes back to {following.id} with what {node.id} asked for, in round {to.round}."
        run.detail = f"{run.detail or ''} {said}".strip()[:600]
        _event(
            session,
            run,
            "back",
            outcome="changes_requested",
            detail=said,
            facts={"to": following.id},
        )
        session.flush()
        return following.id

    def step_held(self, step_id: UUID, detail: str) -> None:
        """A step that does not begin because its run is paused: it says so, and what it
        has waiting in the line of calls leaves the line. An account it was given while
        the cluster had no room for it is given back (26 December: falcone #1413, paused
        so, kept one of the two lanes of a subscription for as long as it was paused)."""
        self._no_room.pop(step_id, None)
        with self.sessions.begin() as session:
            step = session.get(SandboxStep, step_id)
            if step is None or step.state != "pending":
                return
            if step.account_id is not None:
                calls.quietly(session, calls.step_back, step)
                step.account_id = None
            if step.detail != detail[:600]:
                step.detail = detail[:600]
            calls.quietly(session, calls.step_left, step)

    def add_note(
        self,
        run_id: UUID,
        *,
        text: str,
        by: str,
        why: str | None = None,
        step: str | None = None,
    ) -> dict[str, Any]:
        """A note for a step of the run that has not begun: added to what that step is
        told. For the step that begins next, or for the next step of the name given."""
        said = str(text or "").strip()
        if len(said) < 8:
            raise ProjectInvalid("Write the note")
        if len(said) > NOTE_CHARACTERS:
            raise ProjectInvalid(f"A note has at most {NOTE_CHARACTERS:,} characters")
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SandboxRun).where(SandboxRun.id == run_id).with_for_update()
            )
            if run is None:
                raise ProjectNotFound(str(run_id))
            if run.kind not in WORK_KINDS:
                raise ProjectInvalid("Only a run of work on a project takes notes")
            if run.state in FINISHED:
                raise ProjectConflict("The run has ended: no step of it is to come")
            waiting = session.scalar(
                select(func.count())
                .select_from(RunAmendment)
                .where(
                    RunAmendment.run_id == run_id,
                    RunAmendment.kind == "note",
                    RunAmendment.used_at.is_(None),
                    RunAmendment.taken_back_at.is_(None),
                )
            )
            if (waiting or 0) >= NOTES_WAITING:
                raise ProjectConflict(
                    f"{NOTES_WAITING} notes wait for the run's steps already: take one back"
                )
            named = (str(step).strip()[:40] or None) if step else None
            started = self._started_with(session, run) if named else None
            if named and started is not None:
                # A note for a step the run cannot come to again would be told to
                # nobody: it is refused, not kept unseen.
                made = self._amendments(session, run_id)
                current = amend.apply(started, [_note_row(row) for row in made])
                running, pending = self._under_way(session, run)
                sent = {
                    str(row.step) for row in made if row.kind == amend.BACK and row.used_at is None
                }
                to_come = pending | sent | amend.reached(current, running | pending | sent)
                # Between two steps nothing says where the run stands: the note is kept.
                stood = bool(running | pending)
                if stood and current.node(named) is not None and named not in to_come:
                    stands = ", ".join(sorted(running | pending))
                    raise ProjectConflict(
                        f"The run cannot come to {named} again from where it stands "
                        f"({stands}): the note would be told to no step"
                    )
            about = session.scalar(
                select(func.max(SandboxStep.position)).where(
                    SandboxStep.run_id == run_id, SandboxStep.started_at.is_not(None)
                )
            )
            note = RunAmendment(
                run_id=run_id,
                kind="note",
                step=named,
                about=about,
                text=said,
                by=by[:16],
                why=" ".join(str(why or "").split())[:600] or None,
            )
            session.add(note)
            session.flush()
            return _note_row(note)

    def take_back_note(self, run_id: UUID, note_id: UUID) -> dict[str, Any]:
        """Take back a note no step has been told yet."""
        with self.sessions.begin() as session:
            note = session.get(RunAmendment, note_id, with_for_update=True)
            if note is None or note.run_id != run_id:
                raise ProjectNotFound(str(note_id))
            if note.used_at is not None:
                raise ProjectConflict("A step was told this note already")
            if note.taken_back_at is None:
                note.taken_back_at = datetime.now(UTC)
            session.flush()
            return _note_row(note)

    def notes(self, run_id: UUID) -> list[dict[str, Any]]:
        with self.sessions() as session:
            return [
                _note_row(note)
                for note in session.scalars(
                    select(RunAmendment)
                    .where(RunAmendment.run_id == run_id, RunAmendment.kind == "note")
                    .order_by(RunAmendment.created_at)
                )
            ]

    def notes_for(self, step_id: UUID) -> list[dict[str, Any]]:
        """The notes a step that is about to be told its instruction is given: the ones
        that wait for it, and the ones it was told when it was tried before. A step that
        goes on with a part that was left unfinished is the same work: it is given what
        the parts before it were told too."""
        with self.sessions() as session:
            step = session.get(SandboxStep, step_id)
            if step is None:
                return []
            parts = [step.position]
            for before in session.scalars(
                select(SandboxStep)
                .where(SandboxStep.run_id == step.run_id, SandboxStep.position < step.position)
                .order_by(SandboxStep.position.desc())
            ):
                if before.name != step.name or before.outcome != "unfinished":
                    break
                parts.append(before.position)
            return [
                _note_row(note)
                for note in session.scalars(
                    select(RunAmendment)
                    .where(
                        RunAmendment.run_id == step.run_id,
                        RunAmendment.kind == "note",
                        RunAmendment.taken_back_at.is_(None),
                        or_(
                            RunAmendment.used_position.in_(parts),
                            RunAmendment.used_at.is_(None)
                            & or_(RunAmendment.step.is_(None), RunAmendment.step == step.name),
                        ),
                    )
                    .order_by(RunAmendment.created_at)
                )
            ]

    def notes_told(self, step_id: UUID, notes: list[str]) -> None:
        """The step was told these notes: they are used, and no longer taken back."""
        if not notes:
            return
        now = datetime.now(UTC)
        with self.sessions.begin() as session:
            step = session.get(SandboxStep, step_id)
            if step is None:
                return
            for note in session.scalars(
                select(RunAmendment).where(
                    RunAmendment.id.in_([UUID(str(value)) for value in notes]),
                    RunAmendment.run_id == step.run_id,
                    RunAmendment.used_at.is_(None),
                    RunAmendment.taken_back_at.is_(None),
                )
            ):
                note.used_position, note.used_at = step.position, now

    # --- amendments: what is changed for one run while it runs ---------------------------

    @staticmethod
    def _started_with(session: Session, run: SandboxRun) -> Document | None:
        """The flow the run started with, its parts in place: before any amendment."""

        def documents(key: str, version: int) -> Document | None:
            row = session.scalar(
                select(FlowVersion.document).where(
                    FlowVersion.flow_key == key, FlowVersion.version == version
                )
            )
            try:
                return parse(row) if isinstance(row, dict) else None
            except FlowInvalid:
                return None

        data = dict(run.data or {})
        if data.get("flow_unamended"):
            data["flow_document"] = data["flow_unamended"]
        return stages.flow_document(run.kind, data, documents)

    def _flow_anew(self, session: Session, run: SandboxRun, at: str) -> bool:
        """A run that was changed carries its flow with the changes made. Where it
        started with the platform's own flow, what it carries is the platform's own as
        it was when the run was changed: a run that is taken up again would go on by a
        flow the platform has changed since, and miss what it was changed for. So the
        run carries the platform's own as it is now, with the same changes made to it.
        Not where the changes cannot be made to it, or the task the run is taken up at
        is not in it: the run goes on as it was. A version of a flow of the
        administrator's own is what it was, and a run that carried a flow before it
        was changed keeps that one."""
        data = dict(run.data or {})
        unamended = data.get("flow_unamended")
        said = data.get("flow") or {}
        if not unamended or data.get("flow_carried") or int(said.get("version") or 0):
            return False
        bare = {
            key: value
            for key, value in data.items()
            if key not in ("flow_document", "flow_unamended")
        }
        now = stages.flow_document(run.kind, bare, None)
        if now is None or now.as_dict() == unamended:
            return False
        try:
            after = amend.apply(now, [_note_row(row) for row in self._amendments(session, run.id)])
            amend.check(now, after)
        except amend.Refused:
            return False
        if at and after.node(at) is None:
            return False
        run.data = {**data, "flow_unamended": now.as_dict(), "flow_document": after.as_dict()}
        return True

    @staticmethod
    def _amendments(session: Session, run_id: UUID) -> list[RunAmendment]:
        return list(
            session.scalars(
                select(RunAmendment)
                .where(
                    RunAmendment.run_id == run_id,
                    RunAmendment.kind.in_(amend.KINDS),
                    RunAmendment.taken_back_at.is_(None),
                )
                .order_by(RunAmendment.created_at, RunAmendment.id)
            )
        )

    @staticmethod
    def _in_place_of(
        session: Session, run: SandboxRun, started: Document, current: Document, name: str
    ) -> str | None:
        """A task the run's flow no longer has, because the change that put it in was taken
        back: the task that stands where it stood now. What followed it is followed, by
        every change made to the run, taken back or not, until a task the flow has."""
        if current.node(name) is not None:
            return name
        every = list(
            session.scalars(
                select(RunAmendment)
                .where(
                    RunAmendment.run_id == run.id,
                    RunAmendment.kind.in_(amend.DOCUMENT_KINDS),
                )
                .order_by(RunAmendment.created_at, RunAmendment.id)
            )
        )
        try:
            had = amend.apply(started, [_note_row(row) for row in every])
        except amend.Refused:
            return None
        seen: set[str] = set()
        while current.node(name) is None:
            node = had.node(name)
            if node is None or name in seen:
                return None
            seen.add(name)
            following = {found for found in node.next.values() if found}
            # A task put in for one run leads to one task, however it ends.
            if len(following) != 1:
                return None
            name = following.pop()
        return name

    @staticmethod
    def _provider_at(run: SandboxRun, document: Document, name: str) -> str | None:
        """The subscriptions a task may be given to that is put next by hand, as the engine
        would say when it comes to it: whatever writes stays with the run's writer."""
        node = document.node(name)
        if node is None or node.task not in TASKS:
            return None
        return routing.provider_for(node, (run.data or {}).get("ran") or {}, again=True)

    @staticmethod
    def _under_way(session: Session, run: SandboxRun) -> tuple[set[str], set[str]]:
        """The tasks of the run that are under way, and the ones that are next already."""
        running: set[str] = set()
        pending: set[str] = set()
        for name, state in session.execute(
            select(SandboxStep.name, SandboxStep.state).where(
                SandboxStep.run_id == run.id, SandboxStep.state.in_(("pending", "running"))
            )
        ):
            (running if state == "running" else pending).add(str(name))
        at = (run.data or {}).get("at")
        if at:
            # A task of the platform's own that the run stands at.
            running.add(str(at))
        return running, pending

    def amend(
        self,
        run_id: UUID,
        *,
        kind: str,
        step: str | None,
        value: dict[str, Any] | None,
        by: str,
        why: str,
        dry: bool = False,
        ended: str | None = None,
    ) -> dict[str, Any]:
        """Change what this one run follows, from its next step on. The flow with the
        change is checked like a flow that is saved; what breaks a rule of every flow is
        refused, with the rule named. ``dry`` only checks, and says the change in words
        and whether it goes beyond what the run's flow gives. ``ended`` names the task
        whose step is just being concluded: it is no longer under way."""
        value = dict(value or {})
        reason = " ".join(str(why or "").split())[:600]
        if len(reason) < 8:
            raise ProjectInvalid("Say why the run is changed")
        if kind not in amend.KINDS:
            raise ProjectInvalid(f"There is no amendment of the kind {kind}")
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SandboxRun).where(SandboxRun.id == run_id).with_for_update()
            )
            if run is None:
                raise ProjectNotFound(str(run_id))
            return self._amend(
                session,
                run,
                kind=kind,
                step=step,
                value=value,
                by=by,
                reason=reason,
                dry=dry,
                ended=ended,
            )

    def _amend(
        self,
        session: Session,
        run: SandboxRun,
        *,
        kind: str,
        step: str | None,
        value: dict[str, Any],
        by: str,
        reason: str,
        dry: bool = False,
        ended: str | None = None,
    ) -> dict[str, Any]:
        """The change itself, within the caller's transaction."""
        if run.kind not in WORK_KINDS:
            raise ProjectInvalid("Only a run of work on a project can be changed as it runs")
        spent = run.state == "failed" and run.outcome in NOT_TAKEN_UP
        if run.state in FINISHED and not (spent and kind == amend.TIME):
            raise ProjectConflict("The run has ended: no step of it is to come")
        made = self._amendments(session, run.id)
        if len(made) >= amend.AT_MOST:
            raise ProjectConflict(f"A run has at most {amend.AT_MOST} amendments")
        started = self._started_with(session, run)
        if started is None:
            raise ProjectConflict("The flow this run follows cannot be read")
        data = dict(run.data or {})
        running, pending = self._under_way(session, run)
        if ended:
            running.discard(ended)
        name = str(step or "").strip()[:40] or None
        try:
            current = amend.apply(started, [_note_row(row) for row in made])
            if kind == amend.BACK:
                node = amend.back_to(current, name)
                if any(row.kind == amend.BACK and row.used_at is None for row in made):
                    raise ProjectConflict("The run is sent back already: take that back first")
                at = str(data.get("at") or "")
                if at and not pending and running <= {at}:
                    # A run goes back as one of its steps ends. At a task of the
                    # platform's own none is to end: it would be accepted, never begin,
                    # and the run would go on (to the merge, from the checks) all the same.
                    raise amend.Refused(
                        "stands",
                        f"the run stands at {at}, a task of the platform's own, and no "
                        "step of it is under way or next. A run is sent back as a step "
                        f"of it ends, and none is to end before {at} goes on: it would "
                        "not go back. Only a pause holds the run where it stands.",
                    )
                name = node.id
            elif kind == amend.GRANT:
                name = None
                granted = amend.granted(
                    value,
                    by=by,
                    allowed=routing.rounds_allowed(current, data),
                    had=deliver.granted_beyond(data),
                )
                value = {"more": value.get("more")}
            else:
                if name in running:
                    raise amend.Refused(
                        "under_way",
                        f"{name} is under way, and a step ends as it began. Change it "
                        "when it has ended, or pause the run first.",
                    )
                if kind in (amend.SKIP, amend.BEFORE) and name in pending:
                    raise amend.Refused(
                        "under_way",
                        f"{name} is the run's next step already, and keeps its place. "
                        "Its settings and the steps after it can be changed.",
                    )
                after = amend.apply_one(current, kind, name, value)
                amend.check(current, after)
        except amend.Refused as refused:
            raise ProjectInvalid(f"Refused by the rule {refused.rule}: {refused.text}") from refused
        if dry:
            return {
                "text": amend.words(kind, name, value),
                "step": name,
                "beyond": amend.beyond(started, current, kind, name, value),
            }
        about = session.scalar(
            select(func.max(SandboxStep.position)).where(
                SandboxStep.run_id == run.id, SandboxStep.started_at.is_not(None)
            )
        )
        row = RunAmendment(
            run_id=run.id,
            kind=kind,
            step=name,
            about=about,
            text=amend.words(kind, name, value),
            value=value or None,
            by=by[:16],
            why=reason,
        )
        session.add(row)
        session.flush()
        if kind == amend.BACK:
            run.data = {**data, "send_back": {"to": name, "amendment": str(row.id)}}
        elif kind == amend.GRANT:
            run.data = {**data, "rounds_granted": granted}
        else:
            run.data = {
                **data,
                # What the run started with is kept, so that an amendment can be
                # taken back; whether the run carried a flow of its own before.
                "flow_unamended": data.get("flow_unamended") or started.as_dict(),
                "flow_carried": data.get("flow_carried", bool(data.get("flow_document"))),
                "flow_document": after.as_dict(),
            }
        _event(
            session,
            run,
            "amended",
            detail=row.text,
            facts={"kind": kind, "task": name, "by": row.by, "amendment": str(row.id)},
        )
        return _note_row(row)

    def take_back_amendment(self, run_id: UUID, amendment_id: UUID) -> dict[str, Any]:
        """Take an amendment back: the run follows its flow without it from its next step
        on. What a step that began with it did stays done."""
        with self.sessions.begin() as session:
            run = session.scalar(
                select(SandboxRun).where(SandboxRun.id == run_id).with_for_update()
            )
            row = session.get(RunAmendment, amendment_id, with_for_update=True)
            if run is None or row is None or row.run_id != run_id or row.kind not in amend.KINDS:
                raise ProjectNotFound(str(amendment_id))
            if row.taken_back_at is not None:
                return _note_row(row)
            if run.state in FINISHED:
                raise ProjectConflict("The run has ended: there is nothing to take back from")
            data = dict(run.data or {})
            now = datetime.now(UTC)
            if row.kind == amend.BACK:
                if row.used_at is not None:
                    raise ProjectConflict("The run went back already")
                row.taken_back_at = now
                run.data = {**data, "send_back": None}
            elif row.kind == amend.GRANT:
                left_over = deliver.granted_beyond(data) - int((row.value or {}).get("more") or 0)
                row.taken_back_at = now
                run.data = {**data, "rounds_granted": max(0, left_over)}
            else:
                started = self._started_with(session, run)
                if started is None:
                    raise ProjectConflict("The flow this run follows cannot be read")
                running, _pending = self._under_way(session, run)
                of = (row.value or {}).get("id") if row.kind == amend.BEFORE else row.step
                if of in running:
                    raise ProjectConflict(
                        f"{of} is under way, and a step ends as it began: take this back "
                        "when it has ended"
                    )
                left = [
                    _note_row(other)
                    for other in self._amendments(session, run_id)
                    if other.id != row.id
                ]
                try:
                    after = amend.apply(started, left)
                    amend.check(started, after)
                except amend.Refused as refused:
                    raise ProjectConflict(
                        "An amendment made after this one builds on it: take that one "
                        f"back first ({refused.text})"
                    ) from refused
                row.taken_back_at = now
                # A step the change put in that is next already would begin a task the
                # flow no longer has, and end the run: the task that stands in its place
                # is next instead.
                for step in session.scalars(
                    select(SandboxStep).where(
                        SandboxStep.run_id == run.id, SandboxStep.state == "pending"
                    )
                ):
                    if after.node(step.name) is not None:
                        continue
                    instead = self._in_place_of(session, run, started, after, step.name)
                    if instead is None:
                        continue
                    if instead in running or instead in _pending:
                        session.delete(step)
                    else:
                        step.name = instead
                        step.provider = self._provider_at(run, after, instead)
                if any(other["kind"] in amend.DOCUMENT_KINDS for other in left):
                    run.data = {**data, "flow_document": after.as_dict()}
                else:
                    # Nothing is changed any more: the run follows what it started with.
                    kept = {
                        key: found
                        for key, found in data.items()
                        if key not in ("flow_unamended", "flow_carried", "flow_document")
                    }
                    if data.get("flow_carried"):
                        kept["flow_document"] = started.as_dict()
                    run.data = kept
            _event(
                session,
                run,
                "amended",
                detail=f"Taken back: {row.text}",
                facts={"kind": row.kind, "task": row.step, "taken_back": str(row.id)},
            )
            session.flush()
            return _note_row(row)

    def amendment_used(self, run_id: UUID, amendment_id: str) -> None:
        """The run went back as it was told to: said on its page, and not taken back."""
        try:
            wanted = UUID(str(amendment_id))
        except ValueError:
            return
        with self.sessions.begin() as session:
            row = session.get(RunAmendment, wanted)
            if row is not None and row.run_id == run_id and row.used_at is None:
                row.used_at = datetime.now(UTC)
                row.used_position = session.scalar(
                    select(func.max(SandboxStep.position)).where(SandboxStep.run_id == run_id)
                )

    def amendments(self, run_id: UUID) -> dict[str, Any]:
        """What was changed for the run, and what of it can be changed now: its tasks
        with the settings one run may have of its own."""
        with self.sessions() as session:
            run = session.get(SandboxRun, run_id)
            if run is None:
                raise ProjectNotFound(str(run_id))
            made = [
                _note_row(row)
                for row in session.scalars(
                    select(RunAmendment)
                    .where(RunAmendment.run_id == run_id, RunAmendment.kind.in_(amend.KINDS))
                    .order_by(RunAmendment.created_at, RunAmendment.id)
                )
            ]
            # What the run follows now: the flow it carries with what was changed for it,
            # or the version it started with.
            document = self._started_with(session, run)
            carried = (run.data or {}).get("flow_document")
            if carried and (run.data or {}).get("flow_unamended"):
                try:
                    document = parse(carried)
                except FlowInvalid:
                    document = None
            running, pending = self._under_way(session, run)
            tasks: list[dict[str, Any]] = []
            for node in document.nodes if document is not None else ():
                task = TASKS.get(node.task)
                if task is None or task.where == "control":
                    continue
                has = {param.name: param for param in task.params}
                tasks.append(
                    {
                        "id": node.id,
                        "task": node.task,
                        "title": task.title,
                        "where": task.where,
                        "under_way": node.id in running,
                        "next": node.id in pending,
                        "settings": {
                            name: node.params.get(name, has[name].default)
                            for name in amend.SETTINGS
                            if name in has
                        },
                        "minutes": [has["minutes"].low, has["minutes"].high]
                        if "minutes" in has
                        else None,
                    }
                )
            return {
                "made": made,
                "tasks": tasks,
                "rounds_allowed": routing.rounds_allowed(document, dict(run.data or {}))
                if document is not None
                else None,
                # How long the run was under way so far, and how long it may be.
                "minutes_taken": self._minutes(
                    session, run, _aware(run.finished_at) if run.finished_at else datetime.now(UTC)
                ),
                "minutes_allowed": flow_budget("minutes", document.budgets)
                if document is not None
                else None,
                # What the run was given beyond the sandbox image, and what can be added.
                "provided": [
                    {
                        "key": entry.get("key"),
                        "title": entry.get("title"),
                        "adds": entry.get("adds"),
                        "at": entry.get("at"),
                        "service": bool(entry.get("service")),
                        "own": bool(entry.get("own")),
                    }
                    for entry in (run.data or {}).get("provided") or []
                    if isinstance(entry, dict)
                ],
                "can_add": [
                    {"key": known.key, "title": known.title, "adds": known.adds}
                    for known in provide.CATALOGUE.values()
                ],
                # Whether the run, having failed, can be taken up again where it failed.
                "take_up": self._taking_up(session, run),
            }

    def step_output(self, run_id: UUID, name: str) -> dict[str, Any] | None:
        """What the run's latest step of that name produced, whole."""
        with self.sessions() as session:
            step = session.scalar(
                select(SandboxStep)
                .where(SandboxStep.run_id == run_id, SandboxStep.name == name)
                .order_by(SandboxStep.position.desc())
                .limit(1)
            )
            return dict(step.output) if step is not None and step.output else None

    def tries(self, run_id: UUID) -> int:
        """How many times within a day the work of that run was started: runs for the same
        item, or of the same kind by the same section when it has no item."""
        since = datetime.now(UTC) - timedelta(hours=24)
        with self.sessions() as session:
            run = session.get(SandboxRun, run_id)
            if run is None:
                return 0
            query = (
                select(func.count())
                .select_from(SandboxRun)
                .where(SandboxRun.kind == run.kind, SandboxRun.created_at > since)
            )
            if run.item_id is not None:
                query = query.where(SandboxRun.item_id == run.item_id)
            else:
                query = query.where(
                    SandboxRun.project_id == run.project_id, SandboxRun.item_id.is_(None)
                )
            return int(session.scalar(query) or 0)

    def failures(self, project: str) -> int:
        """How many runs of work on the project failed within a day."""
        since = datetime.now(UTC) - timedelta(hours=24)
        with self.sessions() as session:
            return int(
                session.scalar(
                    select(func.count())
                    .select_from(SandboxRun)
                    .join(ProjectRecord, SandboxRun.project_id == ProjectRecord.id)
                    .where(
                        ProjectRecord.name == project,
                        SandboxRun.kind.in_(WORK_KINDS),
                        SandboxRun.state == "failed",
                        SandboxRun.finished_at > since,
                    )
                )
                or 0
            )

    def item_of(self, run_id: UUID) -> UUID | None:
        """The backlog item the run works on, when it works on one."""
        with self.sessions() as session:
            run = session.get(SandboxRun, run_id)
            return run.item_id if run is not None else None

    def hold_queue(self, run_id: UUID, reason: str) -> str | None:
        """Pause the queue the run is an item of, where it runs: its next item is not
        started until the administrator resumes it. Returns the queue's name."""
        with self.sessions.begin() as session:
            queue = session.scalar(
                select(WorkQueue)
                .join(WorkQueueEntry, WorkQueueEntry.queue_id == WorkQueue.id)
                .where(WorkQueueEntry.run_id == run_id, WorkQueue.state == "running")
                .with_for_update(of=WorkQueue)
            )
            if queue is None:
                return None
            queue.state = "paused"
            queue.pause_reason = " ".join(reason.split())[:300]
            return queue.name

    def note_step(self, step_id: UUID, noted: dict[str, Any]) -> None:
        """Add to what a step was given: which prompt, in which wording."""
        with self.sessions.begin() as session:
            step = session.get(SandboxStep, step_id)
            if step is not None and noted:
                step.input = {**(step.input or {}), **noted}

    def note_usage(
        self,
        step_id: UUID,
        used: dict[str, Any],
        *,
        provider: str | None = None,
        said: str | None = None,
    ) -> None:
        """What the step's agent reported using and, for an agent in a sandbox, the model
        it worked with: what its client said, what the flow named, or what the pinned
        client takes by itself."""
        with self.sessions.begin() as session:
            step = session.get(SandboxStep, step_id)
            if step is None:
                return
            worked = (
                worked_with(provider, (step.input or {}).get("model"), said) if provider else None
            )
            step.usage = {**used, **({"worked_with": worked} if worked else {})}

    def usage_totals(self, *, days: int = 30) -> dict[str, Any]:
        """What the runs created in the last ``days`` days used, by project and by
        version of a flow. The supervisor's turns are counted under their own name."""
        since = datetime.now(UTC) - timedelta(days=max(1, min(days, 365)))
        with self.sessions() as session:
            runs = session.scalars(select(SandboxRun).where(SandboxRun.created_at > since)).all()
            used = usage_of(session, [run.id for run in runs])
            projects: dict[str, dict[str, Any]] = {}
            flows: dict[tuple[str, int, bool], dict[str, Any]] = {}

            def add(total: dict[str, Any], run: SandboxRun) -> None:
                spent = used.get(run.id) or {}
                total["runs"] += 1
                total["succeeded"] += run.state == "succeeded"
                total["failed"] += run.state == "failed"
                for name in ("tokens", "cached", "minutes", "sandboxes"):
                    total[name] += int(spent.get(name) or 0)
                total["cost"] = round(total["cost"] + float(spent.get("cost") or 0), 6)

            def empty(**named: Any) -> dict[str, Any]:
                return {
                    **named,
                    "runs": 0,
                    "succeeded": 0,
                    "failed": 0,
                    "tokens": 0,
                    "cached": 0,
                    "minutes": 0,
                    "sandboxes": 0,
                    "cost": 0.0,
                }

            for run in runs:
                data = run.data or {}
                if run.kind == "account_check":
                    continue
                name = str(data.get("project") or "")
                if name:
                    add(
                        projects.setdefault(
                            name,
                            empty(project=name, project_name=data.get("project_name") or name),
                        ),
                        run,
                    )
                flow = data.get("flow") or {}
                key = str(flow.get("key") or FLOW_OF_KIND.get(run.kind) or run.kind)
                version = int(flow.get("version") or 0)
                tried = bool(data.get("evaluation"))
                add(
                    flows.setdefault(
                        (key, version, tried), empty(key=key, version=version, evaluation=tried)
                    ),
                    run,
                )
        return {
            "days": days,
            "since": _when(since),
            "projects": sorted(projects.values(), key=lambda row: -row["tokens"]),
            "flows": sorted(
                flows.values(), key=lambda row: (row["key"], -row["version"], row["evaluation"])
            ),
        }

    def start_evaluation(
        self,
        past_run_id: UUID,
        *,
        flow: dict[str, Any],
        document: dict[str, Any],
        start: str,
        evaluation_id: UUID,
    ) -> dict[str, Any]:
        """Start a run that goes through a past run's work again on another version of
        its flow: the same words, the same commit. Nothing leaves such a run."""
        with self.sessions.begin() as session:
            past = session.get(SandboxRun, past_run_id)
            if past is None:
                raise ProjectNotFound(str(past_run_id))
            data = past.data or {}
            if not data.get("base_sha") or not data.get("repository"):
                raise ProjectInvalid("That run never checked the repository out")
            project = session.get(ProjectRecord, past.project_id) if past.project_id else None
            if project is None or project.archived_at is not None:
                raise ProjectInvalid("The project of that run is not there any more")
            if refusal := paused_refusal(project):
                raise ProjectConflict(refusal)
            kept = ("project", "project_name", "repository", "base_branch", "toolchain")
            run = SandboxRun(
                kind=EVALUATION,
                state="queued",
                title=f"Evaluation: {past.title}"[:300],
                project_id=project.id,
                cancel_requested=False,
                data={},
            )
            session.add(run)
            session.flush()
            run.data = {
                **{name: data[name] for name in kept if name in data},
                **{
                    name: data[name]
                    for name in ("issue", "scope", "section", "application")
                    if name in data
                },
                "flow": flow,
                # The flow as it was when the evaluation started: a draft may change.
                "flow_document": document,
                "evaluation": {"id": str(evaluation_id), "of_run": str(past.id)},
                "at_commit": data["base_sha"],
                "branch": f"engineering-control/evaluation-{run.id.hex[:8]}",
            }
            session.add(
                SandboxStep(run_id=run.id, position=1, name=start, state="pending", attempt=0)
            )
            session.flush()
            return _run_row(run)

    def minutes_running(self, run_id: UUID) -> int:
        """How long the run has been under way, in whole minutes. The time it waited for
        a batch at a provider is left out: the run did nothing then, and a batch may
        take hours. So is the time it lay failed, the time it waited for the
        administrator, the time it was held between its steps, the time its next step
        waited for its turn, and the time it waited for GitHub or Argo CD at a task of
        the platform's own."""
        with self.sessions() as session:
            run = session.get(SandboxRun, run_id)
            return self._minutes(session, run, datetime.now(UTC)) if run is not None else 0

    @staticmethod
    def _minutes(session: Session, run: SandboxRun, now: datetime) -> int:
        """The minutes the run was under way until ``now``."""
        if run.started_at is None:
            return 0
        waited = 0.0
        for handed, made, ended in session.execute(
            select(ModelBatch.submitted_at, ModelBatch.created_at, ModelBatch.ended_at).where(
                ModelBatch.run_id == run.id, ModelBatch.state != "failed"
            )
        ):
            since = max(_aware(handed or made), _aware(run.started_at))
            waited += max(0.0, (_aware(ended) if ended else now).timestamp() - since.timestamp())
        # Nor is the time a run lay failed before it was taken up again.
        waited += float((run.data or {}).get("lay_failed") or 0)
        # Nor the time it waited for the administrator's word: a change that waits a
        # night to be published has not been at work for a night.
        # Nor the time it waited for something outside, at a task of the platform's own:
        # the checks of its pull request on GitHub, a merge that Argo CD brings to
        # staging. Each of those waits has a limit of its own, and nothing is at work
        # meanwhile. Such a wait begins where the run says so and ends with whatever
        # happens to the run next.
        # Nor the time it was held: from the end of the step that was under way when it
        # was paused until it was let go on. What one of the waits above leaves out
        # already is not left out twice.
        # Nor the time its next step waited for its turn: for an account, for a sandbox or
        # for room in the cluster. It is as long as the work of others makes it (24
        # December: twelve runs shared four sandboxes, and one ended over its 480
        # minutes that had waited for most of them). It goes from the end of a step, or
        # from where the run was taken up, until the next step begins.
        asked: datetime | None = None
        outside: datetime | None = None
        turn: datetime | None = None
        held = under_way = False
        since = _aware(run.started_at)
        for kind, facts, at in session.execute(
            select(RunEvent.kind, RunEvent.facts, RunEvent.created_at)
            .where(
                RunEvent.run_id == run.id,
                RunEvent.kind.in_(
                    (
                        "waits",
                        "decided",
                        "finished",
                        "progress",
                        "began",
                        "ended",
                        "taken_up",
                        "paused",
                        "went_on",
                    )
                ),
            )
            .order_by(RunEvent.created_at, RunEvent.id)
        ):
            if held and not under_way and asked is None and outside is None:
                waited += max(0.0, (_aware(at) - since).total_seconds())
            since = max(since, _aware(at))
            if kind == "began" and turn is not None:
                waited += max(0.0, (_aware(at) - turn).total_seconds())
            if kind == "paused" and turn is not None:
                # It waited for its turn until it was held.
                waited += max(0.0, (_aware(at) - turn).total_seconds())
            turn = None
            if kind in ("paused", "went_on"):
                if kind == "went_on" and held and not under_way and asked is None:
                    # Let go on, it stands in the line again until its step begins (25
                    # December: #2292 was taken up held three times, waited 68 minutes
                    # for a place after it was let go on, and ended over its 480).
                    turn = _aware(at) if outside is None else None
                held = kind == "paused"
                continue
            if kind == "ended":
                under_way = False
                if not held and outside is None and asked is None:
                    turn = _aware(at)
                continue
            if kind == "taken_up":
                held, under_way = bool((facts or {}).get("held")), False
                turn = None if held else _aware(at)
            elif kind in ("began", "finished"):
                under_way = kind == "began"
            if kind == "progress":
                outside = outside or _aware(at)
                continue
            if outside is not None:
                waited += max(0.0, (_aware(at) - outside).total_seconds())
                outside = None
            if kind == "waits":
                asked = asked or _aware(at)
            elif kind in ("decided", "finished") and asked is not None:
                waited += max(0.0, (_aware(at) - asked).total_seconds())
                asked = None
        if asked is not None and run.state == "waiting":
            waited += max(0.0, (now - asked).total_seconds())
        if outside is not None and run.state == "running":
            waited += max(0.0, (now - outside).total_seconds())
        if held and not under_way and asked is None and outside is None:
            waited += max(0.0, (now - since).total_seconds())
        if (
            turn is not None
            and run.state == "running"
            and session.scalar(
                select(func.count())
                .select_from(SandboxStep)
                .where(SandboxStep.run_id == run.id, SandboxStep.state == "pending")
            )
        ):
            waited += max(0.0, (now - turn).total_seconds())
        took = (now - _aware(run.started_at)).total_seconds() - waited
        return int(max(0.0, took) // 60)

    def tokens_used(self, run_id: UUID) -> int:
        """How many tokens the run's agents have reported using so far."""
        with self.sessions() as session:
            used = session.scalars(
                select(SandboxStep.usage).where(
                    SandboxStep.run_id == run_id, SandboxStep.usage.is_not(None)
                )
            ).all()
            return sum(int((entry or {}).get("tokens") or 0) for entry in used)

    def step_outputs(self, run_id: UUID, name: str) -> list[dict[str, Any]]:
        """What each of the run's steps of that name produced, in the order they ran.
        Steps that failed, or were given again to another account, produced nothing."""
        with self.sessions() as session:
            steps = session.scalars(
                select(SandboxStep)
                .where(
                    SandboxStep.run_id == run_id,
                    SandboxStep.name == name,
                    SandboxStep.state == "succeeded",
                )
                .order_by(SandboxStep.position)
            ).all()
            return [dict(step.output) for step in steps if step.output]

    def happened(self, run_id: UUID) -> list[dict[str, Any]]:
        """The run's steps that have ended, in the order they ran: which task, how it
        ended and what was said of it, and what it produced. What a loop's model is
        told of the work so far, and where the files it has in hand come from."""
        with self.sessions() as session:
            steps = session.scalars(
                select(SandboxStep)
                .where(
                    SandboxStep.run_id == run_id,
                    SandboxStep.state.in_(("succeeded", "failed")),
                )
                .order_by(SandboxStep.position)
            ).all()
            return [
                {
                    "position": step.position,
                    "name": step.name,
                    "state": step.state,
                    "outcome": step.outcome,
                    "detail": step.detail,
                    "output": dict(step.output) if step.output else {},
                }
                for step in steps
            ]

    def asked_with(self, run_id: UUID) -> dict[str, UUID]:
        """The account the run last asked a model with, for each provider it asked: a
        provider's cache belongs to one account, so the run stays with it."""
        with self.sessions() as session:
            used = session.scalars(
                select(SandboxStep.usage)
                .where(SandboxStep.run_id == run_id, SandboxStep.usage.is_not(None))
                .order_by(SandboxStep.position)
            ).all()
        found: dict[str, UUID] = {}
        for usage in used:
            if not isinstance(usage, dict) or not usage.get("account_id"):
                continue
            try:
                found[str(usage.get("provider"))] = UUID(str(usage["account_id"]))
            except ValueError:
                continue
        return found

    def cost_of(self, run_id: UUID) -> float:
        """What the run's questions to models over an API cost so far, in US dollars,
        where their accounts say what their models cost."""
        with self.sessions() as session:
            used = session.scalars(
                select(SandboxStep.usage).where(
                    SandboxStep.run_id == run_id, SandboxStep.usage.is_not(None)
                )
            ).all()
        total = 0.0
        for entry in used:
            try:
                total += float((entry or {}).get("cost") or 0)
            except (TypeError, ValueError):
                continue
        return round(total, 6)

    def wanted_model(self, step_id: UUID) -> str:
        """The model a step asks for: "" when it names none and its client chooses."""
        with self.sessions() as session:
            step = session.get(SandboxStep, step_id)
            if step is None:
                return ""
            return _wanted_model(step, session.get(SandboxRun, step.run_id))

    def account_learned(
        self,
        account_id: UUID,
        *,
        state: str,
        reason: str | None,
        limited_until: datetime | None,
        model: str | None = None,
        model_only: bool = False,
    ) -> None:
        """Record what a step taught the platform about the account it worked with.

        A refusal of the model the step asked for (``model_only``) closes that model
        alone, until when the provider said, and leaves the account as it was; a step
        that worked with the model opens it again."""
        with self.sessions.begin() as session:
            account = session.get(ProviderAccount, account_id)
            if account is None or account.archived_at is not None:
                return
            now = datetime.now(UTC)
            if model is not None:
                closed = calls.open_models(account, now)
                key = calls.model_key(model)
                if model_only and limited_until is not None:
                    closed[key] = limited_until.astimezone(UTC).isoformat()
                elif state == "ready":
                    closed.pop(key, None)
                account.closed_models = closed or None
                if model_only:
                    account.checked_at = now
                    return
            account.state = state
            account.state_reason = reason[:300] if reason else None
            account.limited_until = limited_until
            account.checked_at = datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _wanted_model(step: SandboxStep, asking: SandboxRun | None) -> str:
    """The model a step asks for, by its own input or its run's: "" when it names none.

    A step of a flow that started keeps what it was started with as a record (provider,
    model, effort): its model is the name in it, not the record written out."""
    named = (step.input or {}).get("model") or ((asking.data or {}) if asking else {}).get("model")
    if isinstance(named, dict):
        named = named.get("model")
    return str(named or "")


def usage_of(session: Session, run_ids: list[UUID]) -> dict[UUID, dict[str, Any]]:
    """What each of the runs used: tokens its agents and the models it asked reported,
    minutes in sandboxes, and what its calls over an API cost where their price is known."""
    found: dict[UUID, dict[str, Any]] = {}
    if not run_ids:
        return found
    rows = session.execute(
        select(
            SandboxStep.run_id,
            SandboxStep.usage,
            SandboxStep.started_at,
            SandboxStep.finished_at,
            SandboxStep.pod_name,
        ).where(SandboxStep.run_id.in_(run_ids))
    ).all()
    seconds: dict[UUID, float] = {}
    for run_id, usage, started, finished, pod_name in rows:
        total = found.setdefault(
            run_id,
            {
                "tokens": 0,
                "input": 0,
                "output": 0,
                "cached": 0,
                "minutes": 0,
                "sandboxes": 0,
                "cost": 0.0,
                "asked": 0,
            },
        )
        try:
            total["cost"] = round(total["cost"] + float((usage or {}).get("cost") or 0), 6)
        except (TypeError, ValueError):
            pass
        # A step that asked a model over an API: no sandbox ran for it.
        asked = started is not None and pod_name is None and bool((usage or {}).get("model"))
        total["asked"] += asked
        for name in ("tokens", "input", "output", "cached"):
            try:
                total[name] += int((usage or {}).get(name) or 0)
            except (TypeError, ValueError):
                continue
        # A step the run's workbench carried out started no sandbox either, and took
        # no time worth counting.
        on_bench = bool(pod_name) and str(pod_name).startswith(BENCH_PREFIX)
        if started is not None and not asked and not on_bench:
            total["sandboxes"] += 1
            if finished is not None:
                took = (_aware(finished) - _aware(started)).total_seconds()
                seconds[run_id] = seconds.get(run_id, 0.0) + max(0.0, took)
    for run_id, took in seconds.items():
        found[run_id]["minutes"] = round(took / 60)
    return found


def first_task(session: Session, key: str, version: int) -> str:
    """The task a run of that version of the flow starts at."""
    if version:
        row = session.scalar(
            select(FlowVersion.document).where(
                FlowVersion.flow_key == key, FlowVersion.version == version
            )
        )
        if isinstance(row, dict) and row.get("start"):
            return str(row["start"])
    return BUILTIN[key].start if key in BUILTIN else "prepare"


def _followed(session: Session, document: Document, key: str, version: int) -> dict[str, Any]:
    """The flow a run follows, as the run records it: its version, and the version in
    force of every part it runs. The run keeps them all."""
    said: dict[str, Any] = {"key": key, "version": version, "sha256": document.sha256()}
    pinned = {}
    for part in parts.calls(document):
        found = in_force(session, part)
        if found is not None:
            pinned[part] = found[0]
    if version or pinned:
        expanded, _, _ = parts.expand(document, pinned=pinned)
        said["has_review"] = any(n.task in REVIEW_TASKS for n in expanded.nodes)
    if pinned:
        said["parts"] = pinned
    return said


def _flow_now(session: Session, key: str) -> dict[str, Any]:
    """The flow of that key at the version in force now, as a run records it."""
    version = in_force(session, key) or (0, "")
    return {"key": key, "version": version[0], "sha256": version[1]}


def application_of(project: ProjectRecord) -> dict[str, Any]:
    """What a step that looks at the project's application is told of it: where it runs,
    whether a test identity is stored, and the Secret that holds it. Never the identity."""
    return {
        "url": project.application_url,
        # Every host a step that looks at the application may reach: the address's own
        # and the others the project names.
        "hosts": [
            host
            for host in dict.fromkeys(
                [application_host(project.application_url), *(project.application_hosts or [])]
            )
            if host
        ],
        "identity": project.application_identity_at is not None,
        "secret": identity_secret(project.id),
    }


def is_finding(item: BacklogItem) -> bool:
    """Whether the item is something an audit found, as opposed to a request."""
    return (item.facts or {}).get("kind") == "finding"


def is_produced(item: BacklogItem) -> bool:
    """Whether a run produced the item (a finding, a proposal), as opposed to someone
    asking for something."""
    return item.source_run_id is not None or bool((item.facts or {}).get("kind"))


def _spent_accounts(session: Session, now: datetime) -> set[UUID]:
    """The accounts whose budget of steps within a day is used up (see sandbox/queues.py)."""
    since = now - timedelta(hours=24)
    spent: set[UUID] = set()
    for budget in session.scalars(
        select(Budget).where(Budget.scope == "account", Budget.per_day.is_not(None))
    ):
        if budget.scope_id is None or budget.per_day is None:
            continue
        used = session.scalar(
            select(func.count())
            .select_from(SandboxStep)
            .where(SandboxStep.account_id == budget.scope_id, SandboxStep.started_at > since)
        )
        if (used or 0) >= budget.per_day:
            spent.add(budget.scope_id)
    return spent
