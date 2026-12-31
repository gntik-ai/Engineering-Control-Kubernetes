"""What each task does: the job its sandbox runs, and what its result means.

A sandbox task has two halves. ``plan`` says what the pod is to do. ``conclude`` reads
what came back and says which of the task's outcomes it is; where that outcome leads is
the flow's to say, not the task's. A platform task has one: ``perform``, which the
platform carries out itself, with its own credentials, once no sandbox is left to run.

Nothing here knows which flow it is part of. The checks that hold whatever the flow (the
other subscription reviews, rounds are bounded, nothing is published without the gate and
the administrator) are the engine's (``interpreter``, ``validate``).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import dataclasses
import functools
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, ClassVar, Final, Protocol

from engineering_control import argo
from engineering_control.agent_models import BY_PLATFORM, flags, flow_model
from engineering_control.dashboard.backlog_items import BacklogItems
from engineering_control.dashboard.project_records import ProjectNotFound, application_host
from engineering_control.dashboard.staging import Staging, StagingUnknown
from engineering_control.engine import checks_reading, provide, reproduction, weighing
from engineering_control.engine.catalogue import (
    AUDITING,
    CHECKS_MINUTES,
    CHECKS_MINUTES_CEILING,
    DEPLOY_MINUTES,
    DEPLOY_MINUTES_CEILING,
    HISTORY_COMMITS,
    ITEM_KINDS,
    REPAIR_ROUNDS,
    REPAIR_ROUNDS_CEILING,
    TASKS,
    UPDATE_ROUNDS,
    UPDATE_ROUNDS_CEILING,
    VERIFYING,
    TaskType,
    updates_made,
)
from engineering_control.engine.document import Document, Node
from engineering_control.engine.prompts import CONTRACTS
from engineering_control.engine.summaries import Summaries
from engineering_control.github_app import ChangedFile, GitHubApp, GitHubAppError, PullState
from engineering_control.sandbox import audit, deliver, discover, steps
from engineering_control.sandbox.flows import Checkouts, End, Plan, why_no_answer
from engineering_control.sandbox.pods import GATEWAY_LABEL
from engineering_control.sandbox.runs import NOTES_SAID, Lease, Runs, StepWork

# What the branch of a run that publishes nothing is called after.
_BRANCH_WORDS: Final = {"audit-code": "audit", "discover-enhancements": "discovery"}


@dataclass
class Services:
    """What tasks work with: the platform's records and its way to GitHub."""

    runs: Runs
    github: GitHubApp | None
    backlog: BacklogItems | None
    checkouts: Checkouts
    # The summaries of projects' code, where the installation keeps them.
    summaries: Summaries | None = None
    # The projects' staging environments, read from Argo CD.
    staging: Staging | None = None
    # The ranking service, where the installation has one: it reads texts, no model
    # is asked.
    ranker: Any = None
    # What each project lets the platform do without asking: open the pull request when
    # the reader passes a change, merge when GitHub's checks are green.
    without_asking: Any = None


@dataclass
class Context:
    """A step as its task sees it."""

    item: StepWork
    document: Document
    node: Node
    task: TaskType
    services: Services
    # Set for a run of the evaluation lab: nothing leaves the run.
    dry: bool = False
    # Which prompt the step was given, with the hash of its wording.
    prompt_used: dict[str, str] | None = None
    # Which model the step's agent was started with, when the flow chose one.
    model_used: dict[str, str] | None = None
    # The agent the task names, as the administrator defined it: what it is told and how
    # it works. None when the task names none.
    agent: dict[str, Any] | None = None
    # The notes that wait for this step: added to what it is told, by whoever follows
    # the run. And the ones it was told, once its instruction is built.
    notes: list[dict[str, Any]] = field(default_factory=list)
    notes_told: list[str] = field(default_factory=list)

    @property
    def data(self) -> dict[str, Any]:
        return self.item.run_data

    @property
    def given(self) -> dict[str, Any]:
        return self.item.input

    @property
    def params(self) -> dict[str, Any]:
        return {**self.task.defaults(), **self.node.params}

    def model(self, provider: str) -> dict[str, str]:
        """The model and the reasoning level the flow chose for this task on that
        subscription: only what was chosen."""
        chosen = (self.node.params.get("models") or {}).get(provider) or {}
        if not chosen and self.agent is not None:
            # What the task leaves open comes from its agent.
            chosen = ((self.agent["settings"].get("models")) or {}).get(provider) or {}
        return {
            key: str(chosen[key]).strip()
            for key in ("model", "effort")
            if isinstance(chosen, dict) and str(chosen.get(key) or "").strip()
        }

    def each(self, over: str) -> int | None:
        """Where the run is in the list it goes through, when the step is inside one."""
        state = self.given.get("each") or {}
        for node in self.document.nodes:
            if node.task == "control.each" and (node.params.get("over") or "areas") == over:
                index = state.get(node.id)
                return int(index) if isinstance(index, int) else None
        return None

    def prompt(self, values: dict[str, Any]) -> str:
        contract = CONTRACTS[str(self.task.prompt)]
        overrides = self.document.prompts.get(contract.name) or {}
        self.prompt_used = {"name": contract.name, "sha256": contract.sha256(overrides)}
        return self.as_agent(contract.render(overrides, values))

    def as_agent(self, prompt: str) -> str:
        """The prompt with what the task's agent is told put before it, when the task
        names an agent. Which agent, and a hash of what it was told, is kept with the
        step."""
        prompt = self._with_notes(prompt)
        if self.agent is None:
            return prompt
        self.prompt_used = {
            **(self.prompt_used or {}),
            "agent": str(self.agent["name"]),
            "agent_sha256": str(self.agent["sha256"]),
        }
        return f"{self.agent['told']}\n\n{prompt}"

    def _with_notes(self, prompt: str) -> str:
        """The instruction with the notes that wait for the step put after it. A note is
        information for the one that works: it takes nothing of the instruction away."""
        if not self.notes:
            return prompt
        self.notes_told = [str(note["id"]) for note in self.notes]
        listed = "\n".join(f"- {' '.join(str(note['text']).split())}" for note in self.notes)
        return f"{prompt}\n\n{NOTES_SAID}{listed}\n"

    async def outputs(self, task: str | tuple[str, ...]) -> list[dict[str, Any]]:
        """What the run's steps of that kind of task produced, in the order they ran."""
        kinds = (task,) if isinstance(task, str) else task
        found: list[dict[str, Any]] = []
        for node in self.document.nodes:
            if node.task in kinds:
                found += await asyncio.to_thread(
                    self.services.runs.step_outputs, self.item.run_id, node.id
                )
        return found

    def setting(self, task: str | tuple[str, ...], name: str, default: int) -> int:
        """A numeric setting of the flow's task of that kind."""
        kinds = (task,) if isinstance(task, str) else task
        for node in self.document.nodes:
            if node.task in kinds:
                try:
                    return int(node.params.get(name, default))
                except (TypeError, ValueError):
                    return default
        return default

    def toolchain(self) -> deliver.Toolchain:
        found = deliver.Toolchain.from_dict(self.data.get("toolchain"))
        return replace(found, workflows=self.workflows_allowed())

    def workflows_allowed(self) -> bool:
        """Whether the administrator let this run's issue change its CI workflows."""
        return (self.data.get("item") or {}).get("workflows") is True

    def minutes(self) -> int:
        wanted = self.node.params.get("minutes")
        if wanted is None and self.agent is not None:
            wanted = self.agent["settings"].get("minutes")
        try:
            return max(5, min(int(wanted or self.params.get("minutes") or 50), 55))
        except (TypeError, ValueError):
            return 50


@dataclass(frozen=True)
class Done:
    """The task ended with one of its outcomes."""

    outcome: str  # what the flow routes on
    label: str  # what the step is recorded as
    detail: str | None = None
    output: dict[str, Any] | None = None
    data: dict[str, Any] = field(default_factory=dict)
    given: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Failed:
    """The task failed, and the run with it."""

    label: str
    detail: str
    output: dict[str, Any] | None = None


@dataclass(frozen=True)
class Again:
    """The task is run once more, with this input."""

    label: str
    detail: str
    given: dict[str, Any]
    output: dict[str, Any] | None = None


Concluded = Done | Failed | Again


@dataclass(frozen=True)
class Performed:
    """What a task of the platform's own came to: an outcome to go on with, or the end
    of the run."""

    outcome: str | None = None
    end: End | None = None
    data: dict[str, Any] = field(default_factory=dict)
    # What the task found cannot change any more (a pull request that was merged): the
    # run goes on from the task after it, also when it is asked again later.
    settled: bool = False


class SandboxTask(Protocol):
    async def plan(self, ctx: Context, lease: Lease | None) -> Plan: ...

    async def conclude(
        self, ctx: Context, commands: list[dict[str, Any]], log: str
    ) -> Concluded: ...


class PlatformTask(Protocol):
    async def perform(self, ctx: Context) -> Performed: ...


def _tail(command: dict[str, Any], limit: int = 400) -> str:
    said = f"{command.get('stdout') or ''}\n{command.get('stderr') or ''}"
    return " ".join(said.split())[-limit:]


def failure_of(command: dict[str, Any]) -> str:
    """What a failed command is handed to a correction with: the failures its output names,
    wherever they stand in it, and its end. Without one that is named, the end alone."""
    named = str(command.get("failing") or "").strip()
    if not named:
        return _tail(command, 3000)
    return f"What it says failed:\n{named[:8000]}\nThe end of its output:\n{_tail(command, 1000)}"


def _last_line(command: dict[str, Any]) -> str:
    lines = str(command.get("stdout") or "").strip().splitlines()
    return lines[-1].strip() if lines else ""


def _words(value: Any, limit: int = 500) -> str:
    return " ".join(str(value or "").split())[:limit]


def _agent(ctx: Context, lease: Lease | None, job: dict[str, Any]) -> Plan:
    """A sandbox for an agent: the account's client, the checkout, and time to work."""
    seconds = ctx.minutes() * 60
    routed = lease is not None and lease.api == "openrouter"
    chosen = ctx.model(lease.provider) if lease is not None else {}
    if routed:
        # Paid by an OpenRouter key: the model is the one the task names there, and
        # what was chosen for the subscription says nothing of it.
        named = str(ctx.node.params.get("routed_model") or "").strip()
        if not named:
            raise ValueError(
                f"{ctx.node.id} is paid by an OpenRouter key and names no model at "
                "OpenRouter: name one in the task's settings."
            )
        if not ctx.task.writes:
            raise ValueError(
                f"{ctx.node.id} does not write a change, and only a task that does can be "
                "paid by an OpenRouter key."
            )
        chosen = {"model": named}
    elif lease is not None and not chosen.get("model") and flow_model(lease.provider):
        # Neither the task nor its agent names a model: the platform does, so that it is
        # not each client's own choice what a maker or a checker works with.
        chosen = {**chosen, "model": str(flow_model(lease.provider)), "by": BY_PLATFORM}
    said = flags(lease.provider, chosen.get("model"), chosen.get("effort")) if lease else []
    for command in job["commands"]:
        if command.get("name") == "agent":
            command["timeout"] = seconds
            argv = command["argv"]
            # Codex reads its prompt from standard input, which its last word says.
            at = len(argv) - 1 if argv and argv[-1] == "-" else len(argv)
            argv[at:at] = said
    if lease is not None and (chosen.get("model") or chosen.get("effort")):
        # Which model the agent was started with: traceable like the prompt's wording.
        ctx.model_used = {"provider": "openrouter" if routed else lease.provider, **chosen}
    labels: dict[str, str] = {}
    if lease is not None and lease.gateway is not None:
        # Paid by an API key: the client reaches its provider through the gateway.
        job = deliver.through_gateway(job, lease.provider, lease.gateway, lease.api)
        labels = dict(GATEWAY_LABEL)
    return Plan(job, workspace=True, memory="6Gi", deadline_seconds=seconds + 600, labels=labels)


def _reader(ctx: Context, lease: Lease | None, prompt: str, schema: dict[str, Any]) -> Plan:
    """An agent that reads and judges: whatever it changes is thrown away."""
    if lease is None:
        raise ValueError("the step needs an account")
    return _agent(ctx, lease, deliver.review_job(lease.provider, lease.generation, prompt, schema))


def _answer(
    ctx: Context, commands: list[dict[str, Any]], *, who: str
) -> tuple[dict[str, Any] | None, Concluded | None]:
    """The agent's answer, or what to do without one: ask once more, or give up."""
    provider = ctx.item.provider or ""
    answer = deliver.agent_answer(provider, commands)
    if answer is not None:
        return answer, None
    why = why_no_answer(provider, commands)
    asked = int(ctx.given.get("asked_again") or 0)
    if asked >= 1:
        return None, Failed("no_answer", f"{who} gave no answer twice: {why}")
    return None, Again(
        "no_answer",
        f"{who} gave no answer ({why}). It is asked again.",
        {**ctx.given, "asked_again": asked + 1},
    )


async def _known(ctx: Context) -> list[str]:
    """What the project's backlog already holds, to recognise what is known."""
    if ctx.services.backlog is None:
        return []
    try:
        return await asyncio.to_thread(ctx.services.backlog.open_titles, ctx.data["project"])
    except ProjectNotFound:
        return []


# --- the workspace ----------------------------------------------------------------------


class Checkout:
    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        data = ctx.data
        github = ctx.services.github
        if github is None:
            raise GitHubAppError("The GitHub App is not configured, so nothing can be checked out")
        issue = data.get("issue") or {}
        if issue.get("number") and not ctx.dry:
            # The issue as it reads now, for the agents. An item of the platform's own
            # carries its text already, and so does past work that is gone through again.
            fresh = await github.issue(data["repository"], int(issue["number"]))
            await asyncio.to_thread(
                ctx.services.runs.merge_data,
                ctx.item.run_id,
                {
                    "issue": {
                        "number": fresh.number,
                        "title": fresh.title or issue["title"],
                        "url": fresh.url or issue.get("url"),
                        "body": fresh.body,
                    }
                },
            )
        toolchain = ctx.toolchain()
        wanted = deliver.Toolchain(
            prepare=toolchain.prepare if ctx.params.get("install", True) else (),
            tests=toolchain.tests if ctx.params.get("baseline") else (),
        )
        word = _BRANCH_WORDS.get(ctx.document.key, ctx.document.key)
        branch = data.get("branch") or f"engineering-control/{word}-{ctx.item.run_id.hex[:8]}"
        return await ctx.services.checkouts.plan(
            ctx.item, branch=branch, toolchain=wanted, commit=data.get("at_commit")
        )

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        base_sha, failure = Checkouts.read(commands)
        if failure is not None or base_sha is None:
            verdict = failure.verdict if failure is not None else None
            return Failed(
                verdict.outcome if verdict else "checkout_failed",
                (verdict.detail if verdict else None) or "The checkout gave no commit.",
            )
        output: dict[str, Any] = {"base_sha": base_sha}
        if ctx.params.get("baseline"):
            by_name = {str(command.get("name")): command for command in commands}
            output["baseline"] = {
                name.removeprefix("baseline "): command.get("exit_code")
                for name, command in by_name.items()
                if name.startswith("baseline ")
            }
        return Done(
            "ok", "prepared", "Checked out and installed.", output=output, data=dict(output)
        )


async def _item_as_it_reads_now(ctx: Context) -> None:
    """The issue as it reads on GitHub now, for the agents. An item of the platform's own
    carries its text already, and so does past work that is gone through again."""
    data = ctx.data
    issue = data.get("issue") or {}
    github = ctx.services.github
    if not issue.get("number") or ctx.dry or github is None:
        return
    fresh = await github.issue(data["repository"], int(issue["number"]))
    await asyncio.to_thread(
        ctx.services.runs.merge_data,
        ctx.item.run_id,
        {
            "issue": {
                "number": fresh.number,
                "title": fresh.title or issue["title"],
                "url": fresh.url or issue.get("url"),
                "body": fresh.body,
            }
        },
    )


def _own_commands(ctx: Context, part: str) -> tuple[tuple[deliver.Command, ...], bool]:
    """The commands a task runs: the ones it names, or the project's. With whether they
    are the task's own."""
    named = ctx.params.get("commands")
    if isinstance(named, list) and named:
        return deliver.commands_of(named), True
    toolchain = ctx.toolchain()
    return (toolchain.prepare if part == "prepare" else toolchain.tests), False


def _failed_command(commands: list[dict[str, Any]], prefix: str) -> dict[str, Any] | None:
    return next(
        (
            command
            for command in commands
            if str(command.get("name")).startswith(prefix) and command.get("exit_code") != 0
        ),
        None,
    )


class Clone:
    """Clone the repository at a branch and start the run's own branch there."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        data = ctx.data
        if ctx.services.github is None:
            raise GitHubAppError("The GitHub App is not configured, so nothing can be checked out")
        await _item_as_it_reads_now(ctx)
        word = _BRANCH_WORDS.get(ctx.document.key, ctx.document.key)
        branch = data.get("branch") or f"engineering-control/{word}-{ctx.item.run_id.hex[:8]}"
        if self._at_pull_request(ctx):
            # The run goes on from the pull request it opened: the commit it is at is
            # fetched by its name and the run's branch starts there again.
            opened = _pull_request(data)
            if opened is None:
                raise ValueError("The run opened no pull request to go on from.")
            plan = await ctx.services.checkouts.plan(
                ctx.item,
                branch=branch,
                toolchain=deliver.Toolchain(),
                commit=opened[1],
                base_branch=self._from(ctx),
            )
            return replace(plan, job=provide.looked_for(plan.job, data))
        return await ctx.services.checkouts.plan(
            ctx.item,
            branch=branch,
            toolchain=deliver.Toolchain(),
            commit=data.get("at_commit"),
            base_branch=self._from(ctx),
            history=self._history(ctx),
            # A run that reads what a commit changed: the commit before it is fetched too.
            parent=bool(data.get("with_parent")),
        )

    @staticmethod
    def _at_pull_request(ctx: Context) -> bool:
        return str(ctx.params.get("at") or "") == "pull_request"

    @staticmethod
    def _history(ctx: Context) -> int:
        """How many of the branch's last commits are read for what changes together."""
        try:
            return max(0, min(int(ctx.params.get("history", HISTORY_COMMITS)), 1000))
        except (TypeError, ValueError):
            return HISTORY_COMMITS

    @staticmethod
    def _from(ctx: Context) -> str:
        """The branch that is cloned: the one the task names, or the project's own."""
        return str(ctx.params.get("branch") or "").strip() or str(ctx.data["base_branch"])

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        base_sha, failure = Checkouts.read(commands)
        if failure is not None or base_sha is None:
            verdict = failure.verdict if failure is not None else None
            return Failed(
                verdict.outcome if verdict else "checkout_failed",
                (verdict.detail if verdict else None) or "The checkout gave no commit.",
            )
        base = self._from(ctx)
        if self._at_pull_request(ctx):
            opened = _pull_request(ctx.data)
            number = opened[0] if opened else 0
            return Done(
                "ok",
                "cloned",
                f"Cloned {ctx.data['repository']} at pull request #{number} "
                f"({base_sha[:12]}): the run goes on from there.",
                output={"base_sha": base_sha, "branch": ctx.data.get("branch"), "history": None},
                # What is collected next is what changed since the pull request as it is.
                # An update that was begun and never added to it is begun again.
                data={
                    "base_sha": base_sha,
                    "update": None,
                    # Where the run's volume was let go while it waited for GitHub, what the
                    # run was given went with it, and it is given it again.
                    **provide.anew(ctx.data, commands),
                },
            )
        said = f"Cloned {ctx.data['repository']} at {base} ({base_sha[:12]})."
        if ctx.data.get("with_parent"):
            # The run reads what the commit changed: the commit before it is where the
            # change starts, and the commit itself is the change.
            before = next((c for c in commands if c.get("name") == "parent"), None)
            parent = _last_line(before) if before and before.get("exit_code") == 0 else ""
            if len(parent) != 40:
                return Failed(
                    "no_parent",
                    f"The commit {base_sha[:12]} has no commit before it that could be read.",
                )
            return Done(
                "ok",
                "cloned",
                f"Cloned {ctx.data['repository']} at the commit {base_sha[:12]}, with the "
                f"commit before it ({parent[:12]}): what lies between is read as a change.",
                output={"base_sha": parent, "head": base_sha, "branch": base, "history": None},
                data={"base_sha": parent, "head": base_sha, "base_branch": base},
            )
        history = next((c for c in commands if c.get("name") == "history"), None)
        read: int | None = None
        if history is not None:
            if history.get("exit_code") == 0:
                counted = str(history.get("stdout") or "").strip().splitlines()[-1:]
                read = int(counted[0]) if counted and counted[0].isdigit() else 0
                said += f" What its last {read:,} commits changed was read, by name."
            else:
                said += (
                    " Its history could not be read, so this run does not know which "
                    "files change together."
                )
        return Done(
            "ok",
            "cloned",
            said,
            output={"base_sha": base_sha, "branch": base, "history": read},
            # What a pull request of the run is opened against is what was cloned.
            data={"base_sha": base_sha, "base_branch": base},
        )


class Install:
    """Run the commands that install what the project needs."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        commands, _own = _own_commands(ctx, "prepare")
        return Plan(deliver.install_job(commands), workspace=True, deadline_seconds=3600)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        ran, own = _own_commands(ctx, "prepare")
        failed = _failed_command(commands, "install ")
        if failed is not None:
            return Failed("install_failed", f"Installing the project failed: {_tail(failed)}")
        lines = [deliver.line_of(command) for command in ran]
        if not ran:
            note = ctx.toolchain().note
            return Done("ok", "nothing_to_install", note or "The project names nothing to install.")
        data: dict[str, Any] = {}
        if own:
            # What was installed with is what the run's agents are told of.
            data["toolchain"] = {
                **(ctx.data.get("toolchain") or {}),
                "prepare": [command.as_dict() for command in ran],
            }
        return Done(
            "ok",
            "installed",
            f"Installed with {len(ran)} command{'s' if len(ran) != 1 else ''}"
            + (" of the flow's own." if own else " of the project's."),
            output={"commands": lines, "own": own},
            data=data,
        )


class Update:
    """Bring the run's pull request up to date with the branch it is for: clone at the
    pull request, fetch that branch as it is now and merge it in. No agent takes part.
    Where files conflict they are left with both sides marked, for an agent to resolve."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        data = ctx.data
        if ctx.services.github is None:
            raise GitHubAppError("The GitHub App is not configured, so nothing can be checked out")
        opened = _pull_request(data)
        if opened is None:
            raise ValueError("The run opened no pull request to bring up to date.")
        word = _BRANCH_WORDS.get(ctx.document.key, ctx.document.key)
        branch = data.get("branch") or f"engineering-control/{word}-{ctx.item.run_id.hex[:8]}"
        plan = await ctx.services.checkouts.plan(
            ctx.item,
            branch=branch,
            toolchain=deliver.Toolchain(),
            commit=opened[1],
            base_branch=str(data["base_branch"]),
            update=True,
        )
        return replace(plan, job=provide.looked_for(plan.job, data))

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        data = ctx.data
        at, failure = Checkouts.read(commands)
        if failure is not None or at is None:
            verdict = failure.verdict if failure is not None else None
            return Failed(
                verdict.outcome if verdict else "checkout_failed",
                (verdict.detail if verdict else None) or "The checkout gave no commit.",
            )
        opened = _pull_request(data)
        number = opened[0] if opened else 0
        base = str(data.get("base_branch") or "")
        stays = f" Pull request #{number} stays open; nothing is merged."
        read = deliver.update_read(commands)
        if read is None:
            ran = next((c for c in commands if c.get("name") == "update"), commands[-1])
            return Failed(
                "update_failed",
                f"{base} could not be merged into pull request #{number}: {_tail(ran)}." + stays,
            )
        if read["state"] == "unrelated":
            return Failed(
                "update_failed",
                f"{base} and pull request #{number} share no history: there is nothing to "
                "merge them at." + stays,
            )
        onto = str(read["onto"])
        if read["state"] == "current":
            return Failed(
                "not_behind",
                f"Pull request #{number} already holds {base} as it is now ({onto[:12]}): "
                "there is nothing to bring up to date, and GitHub does not merge it for "
                "another reason." + stays,
            )
        conflicts = [str(path) for path in read["conflicts"]]
        count = int(read["count"])
        updates = [entry for entry in data.get("updates") or [] if isinstance(entry, dict)]
        last = updates[-1] if updates else {}
        entry = {**last, "sha": at, "onto": onto, "conflicts": count}
        left: dict[str, Any] = {
            # What is tested, scanned and collected next is what the pull request
            # changes on top of the branch as it is now.
            "base_sha": onto,
            "head": str(read["head"]),
            "update": {"from": at, "onto": onto, "conflicts": conflicts, "count": count},
            "updates": [*updates[:-1], entry] if updates else [entry],
            **provide.anew(data, commands),
        }
        if read["state"] == "clean":
            return Done(
                "clean",
                "merged_in",
                f"{base} as it is now ({onto[:12]}) is merged into pull request #{number} "
                f"({at[:12]}) in the run's sandbox; nothing conflicted.",
                output={"onto": onto, "from": at, "conflicts": []},
                data=left,
            )
        named = ", ".join(conflicts[:8]) + (f" and {count - 8} more" if count > 8 else "")
        note = (
            f"Pull request #{number} could not be merged: {base} has moved on, and both "
            f"changed the same files. {base} as it is now ({onto[:12]}) was merged into "
            f"this checkout, and git left {count} file{'s' if count != 1 else ''} with "
            "both sides marked (<<<<<<<, =======, >>>>>>>):\n"
            + "\n".join(f"- {path}" for path in conflicts)
            + (f"\n- and {count - len(conflicts)} more" if count > len(conflicts) else "")
            + "\nThe merge is not concluded: the platform commits what is left here."
        )
        return Done(
            "conflicts",
            "conflicts",
            f"{base} as it is now ({onto[:12]}) and pull request #{number} both changed "
            f"{count} file{'s' if count != 1 else ''}: {named}. They are left with both "
            "sides marked, for an agent to resolve.",
            output={"onto": onto, "from": at, "conflicts": conflicts},
            data={**left, "notes": _noted(ctx, note)},
        )


class Provide:
    """Add to the run's sandbox what a step found missing: fetched onto the run's volume
    or started beside every later step. The image is not changed."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        try:
            entries = provide.wanted(ctx.params)
        except (provide.Unknown, ValueError) as error:
            raise ValueError(str(error)) from error
        return Plan(provide.job(entries), workspace=True, deadline_seconds=2400)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        try:
            entries = provide.wanted(ctx.params)
        except (provide.Unknown, ValueError) as error:
            return Failed("provide_failed", str(error))
        failed = _failed_command(commands, "provide ")
        if failed is not None:
            return Failed(
                "provide_failed",
                f"{provide.failed_of(entries, failed.get('name'))}: {_tail(failed)}",
            )
        before = [entry for entry in ctx.data.get("provided") or [] if isinstance(entry, dict)]
        own = sum(1 for entry in before if entry.get("own"))
        added = []
        for entry in entries:
            if entry.get("own"):
                own += 1
                entry = {**entry, "key": f"own-{own}"}
            elif provide.has(before, str(entry["key"])):
                continue
            added.append(provide.kept(entry, step=ctx.node.id))
        provided = [*before, *added]
        # The run's agents are told what it was given, with the project's own rules.
        toolchain = dict(ctx.data.get("toolchain") or {})
        rules = [str(rule) for rule in toolchain.get("rules") or []]
        rules += [line for line in provide.told(added) if line not in rules]
        services = [entry["title"] for entry in added if entry.get("service")]
        detail = f"Added to the sandbox for this run: {provide.titles(entries)}."
        if services:
            detail += " Started beside every later step: " + ", ".join(services) + "."
        return Done(
            "ok",
            "provided",
            detail,
            output={"added": [{"key": e["key"], "title": e["title"]} for e in added]},
            data={"provided": provided, "toolchain": {**toolchain, "rules": rules}},
            # The step this one was put before is taken with what it was given.
            given={
                key: value
                for key, value in (ctx.item.input or {}).items()
                if key not in provide.NOTED
            },
        )


def _written(data: dict[str, Any]) -> bool:
    """Whether an agent of the run has changed the code since the run started."""
    head = data.get("head")
    return bool(head) and head != data.get("base_sha")


class RunTests:
    """Run the project's tests, without network. Before anything is changed: what
    already fails. After a change: the same commands under the same conditions, compared
    with before, which is what a change has to pass to be published."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        commands, _own = _own_commands(ctx, "tests")
        return Plan(
            deliver.tests_job(commands, after=_written(ctx.data)),
            egress="none",
            workspace=True,
            memory="6Gi",
            deadline_seconds=3600,
        )

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        ran, own = _own_commands(ctx, "tests")
        lines = [deliver.line_of(command) for command in ran]
        results: dict[str, Any] = {}
        said: dict[str, dict[str, Any]] = {}
        for command in commands:
            name = str(command.get("name"))
            for word in ("baseline ", "test "):
                if name.startswith(word):
                    results[name.removeprefix(word)] = command.get("exit_code")
                    said[name.removeprefix(word)] = command

        def line(index: str) -> str:
            return lines[int(index) - 1] if index.isdigit() and int(index) <= len(lines) else index

        failing = [index for index, code in results.items() if code != 0]
        data: dict[str, Any] = {}
        if own:
            # Whatever runs the tests later in the run runs what was run here, and the
            # agents are told of the same commands.
            data["toolchain"] = {
                **(ctx.data.get("toolchain") or {}),
                "tests": [command.as_dict() for command in ran],
            }
        output: dict[str, Any] = {
            "commands": lines,
            "own": own,
            "baseline": results,
            "failing": [line(index) for index in failing],
        }
        if not _written(ctx.data):
            # Before any change: what is found now is what a change is compared with.
            data["baseline"] = results
            data["baseline_by_command"] = {line(index): code for index, code in results.items()}
            if not ran:
                return Done(
                    "passed",
                    "no_tests",
                    "The project names no test commands, so nothing was run.",
                    output=output,
                    data=data,
                )
            if failing:
                return Done(
                    "failed",
                    "tests_failing",
                    f"{len(failing)} of {len(ran)} test commands fail before anything is "
                    "changed: " + "; ".join(output["failing"])[:300],
                    output=output,
                    data=data,
                )
            return Done(
                "passed",
                "tests_passing",
                f"All {len(ran)} test command{'s' if len(ran) != 1 else ''} pass before "
                "anything is changed.",
                output=output,
                data=data,
            )

        # After a change: compared with before, command by command.
        before = ctx.data.get("baseline_by_command")
        if not isinstance(before, dict):
            # The task that checked out and ran the tests in one step kept them by number.
            numbered = ctx.data.get("baseline")
            before = (
                {line(str(index)): code for index, code in numbered.items()}
                if isinstance(numbered, dict)
                else None
            )
        regressions = [index for index in failing if before and before.get(line(index)) == 0]
        already = [line(index) for index in failing if index not in regressions]
        output = {
            **output,
            "regressions": [line(index) for index in regressions],
            "already_failing": already,
            "compared": before is not None,
        }
        if regressions:
            return Done(
                "regression",
                "tests_failed",
                f"{len(regressions)} test command(s) that passed before the change fail "
                "after it: " + "; ".join(output["regressions"])[:300],
                output=output,
                data=data,
                given={
                    "failures": [
                        f"{line(index)}\n{failure_of(said[index])}" for index in regressions
                    ]
                },
            )
        if not ran:
            return Done(
                "passed",
                "no_tests",
                "The project names no test commands, so nothing was run.",
                output=output,
                data=data,
            )
        if already:
            why = (
                "as before the change"
                if before is not None
                else "and they were not run before the change, so there is nothing to compare with"
            )
            return Done(
                "failed",
                "tests_no_worse",
                f"{len(already)} of {len(ran)} test commands fail after the change, {why}: "
                + "; ".join(already)[:300],
                output=output,
                data=data,
            )
        return Done(
            "passed",
            "tests_passed",
            f"All {len(ran)} test command{'s' if len(ran) != 1 else ''} pass after the change.",
            output=output,
            data=data,
        )


class ScanSecrets:
    """Scan what the change publishes for anything that looks like a credential. One found
    ends the run: there is no way on from it."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        return Plan(
            # What is published, as one: a merge's resolution included, a file written
            # and taken out again on the way not.
            deliver.secrets_job(ctx.data["base_sha"]),
            egress="none",
            workspace=True,
            deadline_seconds=900,
        )

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        secrets = next((c for c in commands if c.get("name") == "secrets"), None)
        if secrets is None or secrets.get("exit_code") == 23:
            return Failed(
                "secret_found", "The change holds something that looks like a credential."
            )
        if secrets.get("exit_code") != 0:
            return Failed("scan_failed", f"The scan for secrets did not run: {_tail(secrets)}")
        return Done("ok", "scanned", "No secret was found in the change.")


# --- delivering a change ----------------------------------------------------------------


class Implement:
    # How the agent is called in what is said of its work.
    who = "The implementer"
    what = "resolve the issue"
    # How often it may go on with work it left unfinished, before the reviewer reads it.
    CONTINUED: Final = 3

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        if lease is None:
            raise ValueError("implementing needs an account")
        data = ctx.data
        prompt = ctx.prompt(
            {
                "subject": deliver.subject(data["issue"], data["repository"]),
                "repository": data["repository"],
                "issue": data["issue"],
                "toolchain": ctx.toolchain(),
                "findings": ctx.given.get("findings"),
                "failures": ctx.given.get("failures"),
                "unfinished": ctx.given.get("unfinished"),
                "notes": data.get("notes"),
            }
        )
        job = deliver.implement_job(
            lease.provider,
            lease.generation,
            prompt,
            deliver.commit_message(data["issue"]),
            base_sha=data.get("base_sha"),
        )
        return _agent(ctx, lease, job)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        provider = ctx.item.provider or ""
        answer = deliver.agent_answer(provider, commands)
        agent = next((c for c in commands if c.get("name") == "agent"), commands[0])
        commit = next((c for c in commands if c.get("name") == "commit"), None)
        head = _last_line(commit) if commit and commit.get("exit_code") == 0 else ""
        changed = len(head) == 40 and head != ctx.data.get("base_sha")
        if answer is None:
            # The agent ended without its closing answer: it ran out of time, or the
            # provider cut its last message off. Work it did is not thrown away for that:
            # it is committed, and the reviewer and the tests judge it as it is.
            why = why_no_answer(provider, commands)
            if not changed:
                return Failed("no_answer", f"{self.who} changed nothing and gave no answer: {why}")
            answer = {
                "decision": "COMPLETE",
                "summary": f"{self.who} ended without its closing answer ({why}). What "
                "it changed is committed and is reviewed as it stands.",
                "tests": [],
                "blocked_reason": "",
            }
        if answer.get("decision") != "COMPLETE":
            reason = str(answer.get("blocked_reason") or answer.get("summary") or "no reason given")
            if answer.get("decision") != "UNFINISHED":
                return Failed("blocked", f"{self.who} could not {self.what}: {reason}", answer)
            # 30 December: a maker did a part, said so, and had no other word for it than
            # BLOCKED. What is unfinished goes back to it as long as it moves on.
            left = ctx.given.get("unfinished") or {}
            times = int(left.get("times") or 0)
            before = left.get("head") or ctx.data.get("head") or ctx.data.get("base_sha")
            moved = len(head) == 40 and head != before
            if times < self.CONTINUED and (moved or not times):
                return Again(
                    "unfinished",
                    f"{self.who} did a part and goes on ({times + 1} of {self.CONTINUED}). "
                    f"What it said is left: {reason}",
                    {
                        **ctx.given,
                        "unfinished": {"times": times + 1, "head": head or before, "left": reason},
                    },
                    output=answer,
                )
            if not changed:
                return Failed("blocked", f"{self.who} could not {self.what}: {reason}", answer)
        if len(head) != 40:
            return Failed(
                "commit_failed", f"The change could not be committed: {_tail(commit or agent)}"
            )
        if not changed:
            return Failed("no_change", f"{self.who} says it is done but changed nothing.", answer)
        summary = str(answer.get("summary") or "")
        touched = deliver.touched_files(commands)
        return Done(
            "done",
            "implemented",
            summary[:500],
            output=answer,
            data={
                "maker": provider,
                "head": head,
                "round": int(ctx.given.get("round") or 1),
                # Which files differ from where the run started, for an If to ask about.
                **({"touched": touched} if touched is not None else {}),
            },
            given={"summary": summary},
        )


class Review:
    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        data = ctx.data
        prompt = ctx.prompt(
            {
                "subject": deliver.subject(data["issue"], data["repository"]),
                "repository": data["repository"],
                "base_sha": data["base_sha"],
                "issue": data["issue"],
                "toolchain": ctx.toolchain(),
                "summary": str(ctx.given.get("summary") or ""),
                "notes": data.get("notes"),
                "minutes": ctx.minutes(),
            }
        )
        return _reader(ctx, lease, prompt, deliver.CHECKER_SCHEMA)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        answer, instead = _answer(ctx, commands, who="The reviewer")
        if answer is None:
            return instead or Failed("no_answer", "The reviewer gave no answer.")
        decision = answer.get("decision")
        summary = str(answer.get("summary") or "")[:500]
        if decision == "PASS":
            return Done("pass", "passed", summary, output=answer)
        if decision == "REQUEST_CHANGES":
            findings = [f for f in answer.get("findings") or [] if isinstance(f, dict)]
            return Done(
                "changes",
                "changes_requested",
                f"The reviewer asks for changes: {summary}",
                output=answer,
                given={"findings": findings},
            )
        return Failed("rejected", f"The reviewer stopped the change: {summary}", answer)


# --- the tasks whose instruction the administrator writes ---------------------------------


def _about(data: dict[str, Any]) -> dict[str, Any]:
    """What a run is about, as the tasks with an instruction of their own are told: the
    item it works on, or what it was told to look at."""
    issue = data.get("issue") or {}
    if issue.get("title"):
        return dict(issue)
    scope = data.get("scope") or {}
    return {
        "title": str(scope.get("title") or "").strip() or "(none: the run is about the repository)",
        "body": str(scope.get("text") or ""),
    }


def _instructed(ctx: Context) -> dict[str, Any]:
    """What the prompt of a task with an instruction of its own is put together from."""
    data = ctx.data
    about = _about(data)
    repository = str(data.get("repository") or "")
    if (data.get("issue") or {}).get("title"):
        subject = deliver.subject(about, repository)
    else:
        subject = f"the repository {repository}"
    return {
        "instruction": str(ctx.params.get("instruction") or "").strip(),
        "subject": subject,
        "repository": repository,
        "base_sha": data.get("base_sha"),
        # Whether an agent of this run has changed the code so far.
        "changed": bool(data.get("head")) and data.get("head") != data.get("base_sha"),
        "issue": about,
        "toolchain": ctx.toolchain(),
        "notes": data.get("notes"),
        "summary": str(ctx.given.get("summary") or ""),
        "findings": ctx.given.get("findings"),
        "failures": ctx.given.get("failures"),
        "unfinished": ctx.given.get("unfinished"),
    }


class Change(Implement):
    """An agent that changes the code as an instruction of the flow says. What holds
    for the implementer holds for it: the platform commits, and nothing it wrote is
    published without the review, the tests, the collection and the decision."""

    who = "The agent"
    what = "do its task"

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        if lease is None:
            raise ValueError("changing the code needs an account")
        values = _instructed(ctx)
        about = values["issue"]
        message = (
            deliver.commit_message(about)
            if (ctx.data.get("issue") or {}).get("title")
            else f"Change made by the task {ctx.node.id}"
        )
        job = deliver.implement_job(
            lease.provider,
            lease.generation,
            ctx.prompt(values),
            message,
            base_sha=ctx.data.get("base_sha"),
        )
        return _agent(ctx, lease, job)


class Check:
    """An agent that checks what an instruction of the flow says, and passes it or asks
    for changes. It is not the review a change needs before it is published."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        return _reader(ctx, lease, ctx.prompt(_instructed(ctx)), deliver.CHECKER_SCHEMA)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        answer, instead = _answer(ctx, commands, who="The check")
        if answer is None:
            return instead or Failed("no_answer", "The check gave no answer.")
        decision = answer.get("decision")
        summary = str(answer.get("summary") or "")[:500]
        if decision == "PASS":
            return Done("pass", "passed", summary, output=answer)
        if decision == "REQUEST_CHANGES":
            findings = [f for f in answer.get("findings") or [] if isinstance(f, dict)]
            return Done(
                "changes",
                "changes_requested",
                f"The check asks for changes: {summary}",
                output=answer,
                given={"findings": findings},
            )
        return Failed("rejected", f"The check stopped the work: {summary}", answer)


class Report:
    """An agent that looks into what an instruction of the flow says and reports. The
    report stays with the run, for the administrator and for the agents after it."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        return _reader(ctx, lease, ctx.prompt(_instructed(ctx)), deliver.REPORT_SCHEMA)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        answer, instead = _answer(ctx, commands, who="The agent")
        if answer is None:
            return instead or Failed("no_answer", "The agent gave no report.")
        report = str(answer.get("report") or "").strip()
        summary = _words(answer.get("summary") or report, 500)
        if not report:
            return Failed("no_report", "The agent answered without a report.", answer)
        # A task that is gone back to replaces what it reported before.
        earlier = [
            note
            for note in ctx.data.get("notes") or []
            if isinstance(note, dict) and note.get("task") != ctx.node.id
        ]
        notes = [*earlier, {"task": ctx.node.id, "text": report[: deliver.NOTE_CHARACTERS]}]
        return Done(
            "done",
            "reported",
            summary,
            output={"summary": summary, "report": report[: 4 * deliver.NOTE_CHARACTERS]},
            data={"notes": notes[-deliver.NOTES_KEPT :]},
        )


# --- a fix: its plan, the plan's reader, and the reader of the change ---------------------


def _noted(ctx: Context, text: str) -> list[dict[str, Any]]:
    """The run's notes with this task's own: a task gone back to replaces its note."""
    earlier = [
        note
        for note in ctx.data.get("notes") or []
        if isinstance(note, dict) and note.get("task") != ctx.node.id
    ]
    notes = [*earlier, {"task": ctx.node.id, "text": text[: deliver.NOTE_CHARACTERS]}]
    return notes[-deliver.NOTES_KEPT :]


def _plan_text(plan: dict[str, Any]) -> str:
    changes = "\n".join(
        f"- {change.get('file')}: {change.get('change')}" for change in plan.get("changes") or []
    )
    return (
        "The plan of the fix, said before anything was changed.\n\n"
        f"Cause: {plan.get('cause')}\n\nWhat will change:\n{changes or '(nothing named)'}\n\n"
        f"How the test will tell: {plan.get('test')}\n\nRisk: {plan.get('risk')}"
    )


class PlanFix:
    """The maker of a fix says what the cause is and what it will change, before it
    changes anything. Nothing is written: it reads, and its plan stays with the run."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        return _reader(ctx, lease, ctx.prompt(_instructed(ctx)), deliver.FIX_PLAN_SCHEMA)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        answer, instead = _answer(ctx, commands, who="The planner")
        if answer is None:
            return instead or Failed("no_answer", "The planner gave no answer.")
        cause = _words(answer.get("cause"), 4000)
        if answer.get("decision") != "PLAN":
            reason = _words(answer.get("blocked_reason") or cause or "no reason given", 600)
            return Failed("blocked", f"The cause of the bug was not found: {reason}", answer)
        if not cause:
            return Failed("no_cause", "The planner answered without a cause.", answer)
        before = ctx.data.get("fix_plan") or {}
        plan = {
            "cause": cause,
            "changes": [
                {
                    "file": _words(change.get("file"), 400),
                    "change": _words(change.get("change"), 1500),
                }
                for change in (answer.get("changes") or [])[:20]
                if isinstance(change, dict)
            ],
            "test": _words(answer.get("test"), 1500),
            "risk": _words(answer.get("risk"), 1500),
            # How often a plan was made in this run: a reader's objection sends it back.
            "times": int(before.get("times") or 0) + 1,
            "by": ctx.item.provider,
        }
        return Done(
            "planned",
            "planned",
            cause[:500],
            output=plan,
            data={"fix_plan": plan, "notes": _noted(ctx, _plan_text(plan))},
        )


class CheckFixPlan:
    """A reader of the other subscription judges the plan of a fix against the report
    and the code, before any code is written. A plan it does not accept goes back, as
    often as the task says; after that the fix goes on with the objection as a note."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        plan = ctx.data.get("fix_plan")
        if not isinstance(plan, dict) or not plan.get("cause"):
            raise ValueError(f"{ctx.node.id} has no plan of a fix to read")
        values = {**_instructed(ctx), "plan": plan}
        return _reader(ctx, lease, ctx.prompt(values), deliver.FIX_PLAN_CHECK_SCHEMA)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        answer, instead = _answer(ctx, commands, who="The reader of the plan")
        if answer is None:
            return instead or Failed("no_answer", "The reader of the plan gave no answer.")
        decision = answer.get("decision")
        summary = _words(answer.get("summary"), 500)
        if decision == "ACCEPT":
            return Done("accepted", "accepted", summary, output=answer)
        if decision != "REJECT":
            return Failed("rejected", f"The reader of the plan stopped the fix: {summary}", answer)
        objections = [
            {
                "about": str(entry.get("about") or "cause"),
                "description": _words(entry.get("description"), 1500),
            }
            for entry in (answer.get("objections") or [])[:20]
            if isinstance(entry, dict) and str(entry.get("description") or "").strip()
        ] or [{"about": "cause", "description": summary or "The plan was not accepted."}]
        times = int((ctx.data.get("fix_plan") or {}).get("times") or 1)
        try:
            back = max(0, min(int(ctx.params.get("back", 1)), 3))
        except (TypeError, ValueError):
            back = 1
        if times <= back:
            return Done(
                "rejected",
                "rejected",
                f"The reader does not accept the plan: {summary}",
                output=answer,
                given={"findings": objections},
            )
        listed = "\n".join(f"- [{entry['about']}] {entry['description']}" for entry in objections)
        note = (
            "A reader of the other subscription did not accept the plan of the fix, and "
            "it was not changed to its satisfaction. Its objections stand beside the "
            f"plan; weigh both.\n\n{summary}\n\n{listed}"
        )
        return Done(
            "disputed",
            "disputed",
            f"The reader still does not accept the plan: {summary}",
            output=answer,
            data={"notes": _noted(ctx, note)},
        )


class ReviewFix:
    """The reader of a fix answers four named questions, each with the passage of the
    change the answer rests on, and then passes the change or asks for changes. The
    platform checks that each passage is in the change as it was collected: an answer
    that rests on words the change does not have is asked for once more, and then
    counts as not supported."""

    who = "The reader of the fix"

    @staticmethod
    def collected(ctx: Context) -> dict[str, Any]:
        """The change as it was collected, which the passages are checked against."""
        change = ctx.data.get("change")
        if not isinstance(change, dict) or not str(change.get("diff") or "").strip():
            raise ValueError(
                f"{ctx.node.id} reads a change that was not collected: put Collect the "
                "change before it"
            )
        head = ctx.data.get("head")
        if head and change.get("head") and change["head"] != head:
            raise ValueError(
                f"{ctx.node.id} reads a change that was written again after it was "
                "collected: collect it again before it"
            )
        return change

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        self.collected(ctx)
        data = ctx.data
        summary = str(ctx.given.get("summary") or "")
        judged = str(ctx.node.params.get("other_than") or "")
        if not summary and judged:
            # What the maker said of its change, when tasks ran between it and this one.
            outputs = await asyncio.to_thread(
                ctx.services.runs.step_outputs, ctx.item.run_id, judged
            )
            summary = str((outputs[-1] if outputs else {}).get("summary") or "")
        prompt = ctx.prompt(
            {
                "subject": deliver.subject(data["issue"], data["repository"]),
                "repository": data["repository"],
                "base_sha": data["base_sha"],
                "issue": data["issue"],
                "toolchain": ctx.toolchain(),
                "summary": summary,
                "notes": data.get("notes"),
                "unsupported": ctx.given.get("unsupported"),
                # A fix of the past, read to measure the reading: it goes nowhere.
                "measured": bool(data.get("measure")),
            }
        )
        return _reader(ctx, lease, prompt, deliver.FIX_REVIEW_SCHEMA)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        answer, instead = _answer(ctx, commands, who=self.who)
        if answer is None:
            return instead or Failed("no_answer", f"{self.who} gave no answer.")
        change = self.collected(ctx)
        read = weighing.read(
            answer, str(change.get("diff") or ""), complete=bool(change.get("diff_complete", True))
        )
        decision = answer.get("decision")
        summary = _words(answer.get("summary"), 500)
        if decision not in ("PASS", "REQUEST_CHANGES"):
            # What it answered stays with the step: a measurement counts it.
            return Failed(
                "rejected", f"{self.who} stopped the change: {summary}", {**answer, "read": read}
            )
        if read["unsupported"] and not ctx.given.get("unsupported"):
            # Asked once more, told which passage was not found.
            return Again(
                "unsupported",
                f"{self.who} rests on a passage that is not in the change "
                f"({', '.join(read['unsupported'])}). It is asked again.",
                {**ctx.given, "unsupported": read["unsupported"]},
                output={**answer, "read": read},
            )
        findings = [f for f in answer.get("findings") or [] if isinstance(f, dict)]
        output = {**answer, "read": read}
        told = weighing.told(read)
        if decision == "PASS" and not read["against"]:
            flags = weighing.flags(read)
            kept = {"by": ctx.item.provider, "decision": "pass", "flags": flags, "read": read}
            return Done(
                "pass",
                "passed",
                summary + (f" Still in doubt: {'; '.join(flags)}." if flags else ""),
                output=output,
                data={"fix_review": kept, "notes": _noted(ctx, f"{self.who} passed it.\n{told}")},
            )
        if decision == "PASS":
            # It says pass, and one of its own answers says the change is not a fix.
            summary = (
                f"{self.who} passed the change while saying that "
                + " and ".join(
                    weighing.SAID.get(read["answers"][name]["answer"], name)
                    for name in read["against"]
                )
                + f". That is not a pass. {summary}"
            )
        return Done(
            "changes",
            "changes_requested",
            f"{self.who} asks for changes: {summary}",
            output=output,
            data={"fix_review": {"by": ctx.item.provider, "decision": "changes", "read": read}},
            given={"findings": findings or weighing.as_findings(read)},
        )


class CheckChange:
    """The validation every change passes before it can be published."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        return Plan(
            deliver.verify_job(ctx.data["base_sha"], ctx.toolchain()),
            egress="none",
            workspace=True,
            memory="6Gi",
            deadline_seconds=3600,
        )

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        baseline = ctx.data.get("baseline") or {}
        toolchain = ctx.toolchain()
        regressions: list[str] = []
        already: list[str] = []
        for command in commands:
            name = str(command.get("name"))
            if not name.startswith("test ") or command.get("exit_code") == 0:
                continue
            index = name.removeprefix("test ")
            text = toolchain.tests[int(index) - 1].text if index.isdigit() else name
            if baseline.get(index) == 0:
                regressions.append(f"{text}\n{failure_of(command)}")
            else:
                already.append(text)
        output = {
            "regressions": [entry.split("\n", 1)[0] for entry in regressions],
            "already_failing": already,
        }
        secrets = next((c for c in commands if c.get("name") == "secrets"), None)
        if secrets is None or secrets.get("exit_code") == 23:
            return Failed(
                "secret_found", "The change holds something that looks like a credential.", output
            )
        if secrets.get("exit_code") != 0:
            return Failed(
                "scan_failed", f"The scan for secrets did not run: {_tail(secrets)}", output
            )
        if regressions:
            return Done(
                "regression",
                "tests_failed",
                f"{len(regressions)} test command(s) that passed before the change fail after it.",
                output=output,
                given={"failures": regressions},
            )
        note = f" {len(already)} command(s) failed before the change as well." if already else ""
        return Done(
            "ok", "verified", f"The tests pass and no secret was found.{note}", output=output
        )


class CollectChange:
    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        return Plan(
            deliver.bundle_job(ctx.data["base_sha"]),
            egress="none",
            workspace=True,
            cpu="1",
            memory="2Gi",
            deadline_seconds=600,
        )

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        bundle = steps.parse_artifact(log, "bundle")
        if bundle is None or not isinstance(bundle.get("files"), list):
            return Failed(
                "bundle_failed", f"The change could not be collected: {_tail(commands[-1])}"
            )
        paths = [str(file.get("path")) for file in bundle["files"]]
        # A fix of the past that is only read, in a measurement, is not an agent's change
        # on its way to GitHub: what it touched is what it touched.
        refused = (
            []
            if ctx.data.get("measure")
            else deliver.protected_paths(paths, workflows=ctx.workflows_allowed())
        )
        if refused:
            return Failed(
                "protected_files",
                "The change touches files an agent may not change: " + ", ".join(refused[:10]),
                {"files": [{"path": p, "status": "?"} for p in paths]},
            )
        change = {
            "summary": str(bundle.get("summary") or ""),
            "files": [{"path": f.get("path"), "status": f.get("status")} for f in bundle["files"]],
            "diff": str(bundle.get("diff") or ""),
            "diff_complete": bool(bundle.get("diff_complete")),
            "head": bundle.get("head"),
        }
        return Done(
            "ok",
            "bundled",
            str(bundle.get("summary") or ""),
            output=bundle,
            data={"change": change},
        )


class Approval:
    """The administrator's decision. The run waits here; nothing is decided by waiting."""

    WAIT: Final = ("ready", "A change is ready. Publish it as a pull request, or discard it.")
    # What the administrator is asked when the flow goes on to merge what it publishes.
    WAIT_MERGES: Final = (
        "ready",
        "A change is ready. Publish it as a pull request, which the platform merges by "
        "itself once all of GitHub's checks are green, or discard it.",
    )

    @classmethod
    def wait(
        cls, document: Document, node: Node, data: dict[str, Any] | None = None
    ) -> tuple[str, str]:
        """What the run waits with at this decision: whether deciding to publish is
        deciding to merge as well, and whether the change came here in doubt."""
        # Whether the decision is one to merge as well was worked out where the run came
        # here, with what its project lets the platform do by itself.
        known = data or {}
        merges = known["merges"] if "merges" in known else merges_after(document, node)
        outcome, said = cls.WAIT_MERGES if merges else cls.WAIT
        weighed = (data or {}).get("fix_weighing") or {}
        if weighed.get("in_doubt"):
            why = "; ".join(str(reason) for reason in weighed.get("why") or [])[:400]
            said = said.replace(
                "A change is ready.", f"A change is ready, and it is in doubt: {why}.", 1
            )
        return outcome, said

    async def perform(self, ctx: Context) -> Performed:
        if ctx.dry:
            return Performed(
                end=End(
                    "succeeded",
                    "evaluated",
                    "The change was collected. Nothing is published in an evaluation.",
                )
            )
        decision = ctx.data.get("decision")
        if decision == "discard":
            return Performed(end=End("cancelled", "discarded", "The change was discarded."))
        if decision != "publish":
            return Performed(
                end=End("failed", "unfinished", "The run ended without a change to decide on.")
            )
        return Performed(outcome="publish")


# How a decision is marked that no one was asked for: the project is set so.
UNASKED: Final = "unasked"


def _changed_files(bundle: dict[str, Any]) -> list[ChangedFile] | None:
    """The files of a collected change, or None where it cannot be read."""
    try:
        return [
            ChangedFile(
                path=str(file["path"]),
                mode=str(file["mode"]),
                content=None
                if file.get("content") is None
                else base64.b64decode(file["content"], validate=True),
            )
            for file in bundle["files"]
        ]
    except (KeyError, TypeError, ValueError, binascii.Error):
        return None


async def _collected(ctx: Context) -> dict[str, Any] | None:
    """The run's change as it was last collected. A flow may collect at more than one
    task (the change, a repair, an update): the one that is the change as it stands is
    the one whose commit the run names, and no other task's older collection."""
    bundles = await ctx.outputs("change.collect")
    head = (ctx.data.get("change") or {}).get("head")
    mine = [bundle for bundle in bundles if head and bundle.get("head") == head]
    if mine:
        return mine[-1]
    return bundles[-1] if bundles else None


# How a line begins that git wrote where two sides of a merge met and nobody resolved it.
_MARKERS: Final = (b"<<<<<<< ", b">>>>>>> ")


def _still_marked(files: list[ChangedFile], conflicted: list[str]) -> list[str]:
    """The files that were in conflict and still carry git's marks of it."""
    wanted = set(conflicted)
    return [
        file.path
        for file in files
        if file.path in wanted
        and file.content is not None
        and any(line.startswith(_MARKERS) for line in file.content.splitlines())
    ]


async def without_asking_of(services: Services, data: dict[str, Any]) -> dict[str, Any]:
    """What the run's project lets the platform do without asking."""
    project = str(data.get("project") or "")
    if services.without_asking is None or not project:
        return {}
    try:
        return dict(await asyncio.to_thread(services.without_asking.of, project))
    except Exception:  # noqa: BLE001 - a setting that cannot be read is one that is off
        return {}


# The flows whose change is published without asking where the project is set so: the
# ones that fix a bug or deliver an issue, and no other.
UNASKED_FLOWS: Final = ("fix-bug", "fix-bug-weighed", "deliver-issue")


async def publishes_unasked(services: Services, document: Document, data: dict[str, Any]) -> bool:
    """Whether the change of this run is published when the reader has passed it, without
    the administrator being asked: the project is set so, the flow is one that fixes or
    delivers, the change is not in doubt and the run is no measurement."""
    if document.key not in UNASKED_FLOWS or data.get("measure"):
        return False
    if (data.get("fix_weighing") or {}).get("in_doubt"):
        return False
    return bool((await without_asking_of(services, data)).get("publish_unasked"))


class PullRequest:
    async def perform(self, ctx: Context) -> Performed:
        data = ctx.data
        services = ctx.services
        bundles = await ctx.outputs("change.collect")
        bundle = bundles[-1] if bundles else None
        if services.github is None or bundle is None:
            return Performed(end=End("failed", "publish_failed", "There is no change to publish."))
        files = _changed_files(bundle)
        if files is None:
            return Performed(
                end=End("failed", "publish_failed", "The collected change could not be read.")
            )
        issue = data["issue"]
        body = "\n\n".join(
            [
                f"Resolves #{issue['number']}."
                if issue.get("number")
                # An item of the platform's backlog has no issue to close: the pull
                # request says itself what was asked for.
                else "What was asked for:\n\n" + str(issue.get("body") or issue["title"])[:20_000],
                str((data.get("change") or {}).get("summary") or ""),
                "Made by Engineering Control: implemented by an agent on one subscription, "
                "reviewed by an agent on another, tests run in a sandbox. "
                + (
                    "Published when the reader passed it, as this project is set to."
                    if data.get("decided_at") == UNASKED
                    else "Published after the administrator's approval."
                ),
                *([FOLLOWED] if merges_after(ctx.document, ctx.node, by_itself=True) else []),
            ]
        )
        try:
            pull = await services.github.publish(
                data["repository"],
                base_branch=data["base_branch"],
                base_sha=data["base_sha"],
                branch=data["branch"],
                message=deliver.commit_message(issue),
                title=str(issue["title"]),
                body=body,
                files=files,
            )
        except GitHubAppError as error:
            # Not the end: the administrator can try again once the cause is removed.
            return Performed(
                end=End(
                    "waiting",
                    "publish_failed",
                    wait=("publish_failed", f"Publishing failed: {error}"),
                )
            )
        opened = {"number": pull.number, "url": pull.url, "sha": pull.sha}
        item_id = await asyncio.to_thread(services.runs.item_of, ctx.item.run_id)
        if services.backlog is not None and item_id is not None:
            # An issue of the repository is closed by GitHub when the pull request is
            # merged, and the next import says so. An item of the platform's own has
            # nothing else to close it: what it asked for now exists as a pull request.
            closes = None if issue.get("number") else "done"
            await asyncio.to_thread(
                functools.partial(
                    services.backlog.note_facts, item_id, {"pull_request": opened}, state=closes
                )
            )
        return Performed(
            outcome="ok",
            end=End(
                "succeeded",
                "published",
                f"Pull request #{pull.number} is open.",
                data={"pull_request": opened},
            ),
        )


# What a pull request says of itself where the run goes on to follow it.
FOLLOWED: Final = (
    "Engineering Control follows this pull request: it waits for GitHub's checks, "
    "repairs what is red on this branch, and merges once every check is green. Please "
    "do not merge it by hand, and not while a check is red or still running."
)


async def _stands(ctx: Context, number: int, *, reviews: bool = True) -> PullState | None:
    """How the run's pull request stands on GitHub right now; None where that cannot be
    read. Whether it conflicts is what GitHub worked out last: just after a push that can
    still be the answer for the commit before. What the run pushed cannot conflict with a
    branch it holds all of, so that answer is not believed."""
    github = ctx.services.github
    if github is None:
        return None
    repository = str(ctx.data["repository"])
    try:
        stands = await github.pull_state(repository, number, reviews=reviews)
    except GitHubAppError:
        return None
    found = _pull_request(ctx.data)
    base = str(ctx.data.get("base_branch") or "")
    if not stands.conflicts or stands.state != "open" or found is None or not base:
        return stands
    try:
        onto = await github.head_of(repository, base)
        if await github.ahead(repository, found[1], onto) == 0:
            return replace(stands, conflicts=False)
    except GitHubAppError:
        pass  # How far the branch moved on is not known: what GitHub says stands.
    return stands


async def _outside(
    ctx: Context, number: int, sha: str, stands: PullState | None, *, outcome: str
) -> Performed | None:
    """What became of the run's pull request outside the run: somebody merged it on
    GitHub, or closed it. The run says so, and says how GitHub's checks stood on what
    was merged; it does not pretend to have merged it."""
    if stands is None or stands.state == "open":
        return None
    data = ctx.data
    if stands.state == "closed":
        return Performed(
            end=End(
                "cancelled",
                "closed",
                f"Pull request #{number} was closed on GitHub without being merged. The "
                "run ends here; nothing is merged.",
            )
        )
    github = ctx.services.github
    who = f" by {stands.merged_by}" if stands.merged_by else ""
    red: list[str] = []
    stood = "unknown"
    try:
        if github is None:
            raise GitHubAppError("no client")
        checks = await github.checks(str(data["repository"]), stands.head or sha)
        stood = checks.state
        if checks.state == "failed":
            red = list(checks.failed)
            how = (
                f"{len(checks.failed)} of {checks.total} checks of GitHub's are red on what "
                f"was merged: {', '.join(checks.failed)}. It was not green."
            )
        elif checks.state == "pending":
            red = list(checks.pending)
            how = (
                f"Its checks had not finished ({checks.done} of {checks.total} done): it "
                "was merged before GitHub had checked it."
            )
        elif checks.state == "none":
            how = "GitHub ran no checks on it."
        else:
            how = f"All {checks.total} checks of GitHub's had passed it."
    except GitHubAppError:
        how = "How its checks stood could not be read."
    moved = (
        ""
        if not stands.head or stands.head == sha
        else " It holds commits the platform did not write."
    )
    merged = {
        **(data.get("pull_request") or {}),
        "merged": stands.merge_commit or True,
        # ``checks``: how GitHub's checks stood on what was merged ("passed", "failed",
        # "pending", "none", or "unknown" where they could not be read); ``red``: the
        # ones that had failed or had not finished.
        "merged_outside": {"by": stands.merged_by or None, "checks": stood, "red": red[:20]},
    }
    item_id = await asyncio.to_thread(ctx.services.runs.item_of, ctx.item.run_id)
    if ctx.services.backlog is not None and item_id is not None:
        await asyncio.to_thread(
            functools.partial(
                ctx.services.backlog.note_facts, item_id, {"pull_request": merged}, state="done"
            )
        )
    return Performed(
        outcome=outcome,
        settled=True,
        end=End(
            "succeeded",
            "merged_outside",
            f"Pull request #{number} was merged on GitHub{who}, not by the platform. {how}{moved}",
            data={"pull_request": merged},
        ),
    )


def _pull_request(data: dict[str, Any]) -> tuple[int, str] | None:
    """The pull request the run opened, as its number and the commit it is for."""
    pull = data.get("pull_request") or {}
    number, sha = pull.get("number"), str(pull.get("sha") or "")
    if isinstance(number, int) and number > 0 and len(sha) == 40:
        return number, sha
    return None


class Checks:
    """Wait for what GitHub runs on the pull request the run opened. The platform asks
    GitHub from time to time; no sandbox runs meanwhile."""

    # How often GitHub is asked, and how long checks that have not appeared are waited for
    # before it is said that there are none.
    POLL_SECONDS: Final = 30
    APPEAR_SECONDS: Final = 120
    # After the failed jobs were started again GitHub still shows how they ended before,
    # for a moment: what it says is not read until then.
    RERUN_SECONDS: Final = 60
    # A check GitHub cancelled did not fail: it is started again, not at once (what
    # cancelled it is to get through first) and not for ever.
    CANCELLED_SECONDS: Final = 180
    CANCELLED_RERUNS: Final = 3

    async def perform(self, ctx: Context) -> Performed:
        data = ctx.data
        found = _pull_request(data)
        github = ctx.services.github
        if found is None or github is None:
            return Performed(
                end=End("failed", "no_pull_request", "The run opened no pull request to check.")
            )
        number, sha = found
        if data.get("decision") == "discard" and data.get("decided_at") == Merge.WAIT[0]:
            # Asked whether to merge what the checks passed: the administrator leaves it.
            return Performed(
                end=End(
                    "succeeded",
                    "left_open",
                    f"GitHub's checks passed pull request #{number}. It is left open, as "
                    "the administrator said; nothing is merged.",
                )
            )
        if data.get("decision") == "discard":
            # Asked after the checks could not be read: the administrator stops here.
            return Performed(
                end=End("cancelled", "stopped", f"Stopped. Pull request #{number} stays open.")
            )
        kept = dict(data.get("checks") or {})
        if kept.get("sha") != sha:
            kept = {"sha": sha}
        now = time.time()
        since = float(kept.get("since") or now)
        if kept.get("result") in ("passed", "failed"):
            # Asked again after the checks ended (the launcher started anew): as it was.
            return self._ended(ctx, number, kept)
        if kept.get("asked") and now - float(kept["asked"]) < self.POLL_SECONDS:
            return Performed(end=End("running", "checking", kept.get("said"), again=True))
        if kept.get("reran_at") and now - float(kept["reran_at"]) < self.RERUN_SECONDS:
            return Performed(
                end=End(
                    "running",
                    "checking",
                    str(kept.get("said") or "")
                    or f"The failed checks of pull request #{number} were started again; "
                    "waiting for them.",
                    again=True,
                )
            )
        stands = await _stands(ctx, number, reviews=False)
        gone = await _outside(ctx, number, sha, stands, outcome="merged")
        if gone is not None:
            return gone
        if stands is not None and stands.conflicts and ctx.node.next.get("conflicts"):
            # GitHub does not run a pull request's workflows while it conflicts, and
            # what it checked could not be merged: there is nothing to wait for.
            return _in_conflict(number, str(data.get("base_branch") or ""))
        try:
            checks = await github.checks(str(data["repository"]), sha)
        except GitHubAppError as error:
            if "not allowed" in str(error):
                # Nothing a later try cures: the app has to be given the permission.
                return Performed(
                    end=End(
                        "waiting",
                        "checks_unreadable",
                        wait=(
                            "checks_unreadable",
                            f"Pull request #{number} is open, but GitHub's checks cannot be "
                            f"read: {error} Then decide to publish again, which only looks at "
                            "the checks again; discarding stops here and leaves the pull "
                            "request open.",
                        ),
                    )
                )
            said = f"GitHub's checks on pull request #{number} could not be read just now: {error}"
            return Performed(
                end=End(
                    "running",
                    "checking",
                    said,
                    again=True,
                    data={"checks": {**kept, "since": since, "asked": now, "said": said}},
                )
            )
        minutes = max(
            5, min(int(ctx.params.get("minutes") or CHECKS_MINUTES), CHECKS_MINUTES_CEILING)
        )
        waited = now - since
        seen = {"sha": sha, "since": since, "asked": now, "total": checks.total}
        if kept.get("cancelled_reruns"):
            seen["cancelled_reruns"] = int(kept["cancelled_reruns"])
        if checks.state == "failed":
            names = ", ".join(checks.failed)
            return self._ended(
                ctx,
                number,
                {
                    **seen,
                    "result": "failed",
                    "said": f"{len(checks.failed)} of {checks.total} checks of GitHub's failed "
                    f"on pull request #{number}: {names}.",
                    "failed": list(checks.failed),
                    "jobs": [
                        {"name": job.name, "check": job.check, "job": job.job, "run": job.run}
                        for job in checks.jobs
                    ],
                },
            )
        if checks.state == "passed":
            return self._ended(
                ctx,
                number,
                {
                    **seen,
                    "result": "passed",
                    "said": f"All {checks.total} checks of GitHub's passed on pull request "
                    f"#{number}.",
                },
            )
        if checks.cancelled and len(checks.cancelled) == len(checks.pending):
            # Nothing runs any more and nothing failed: GitHub stopped what is left.
            return await self._cancelled(ctx, number, checks, kept, seen, now)
        if checks.state == "none" and waited >= self.APPEAR_SECONDS:
            allowed = bool(ctx.params.get("allow_none"))
            return self._ended(
                ctx,
                number,
                {
                    **seen,
                    "result": "passed" if allowed else "failed",
                    "said": f"GitHub runs no checks on pull request #{number}."
                    + ("" if allowed else " Nothing checked it, so it does not count as passed."),
                },
            )
        if waited >= minutes * 60:
            names = ", ".join(checks.pending) or "none has appeared"
            return self._ended(
                ctx,
                number,
                {
                    **seen,
                    "result": "failed",
                    "said": f"GitHub's checks on pull request #{number} did not finish within "
                    f"{minutes} minutes: {names}.",
                    "failed": list(checks.pending),
                },
            )
        said = (
            f"Waiting for GitHub's checks on pull request #{number}: {checks.done} of "
            f"{checks.total} done."
            if checks.total
            else f"Waiting for GitHub's checks on pull request #{number} to appear."
        )
        return Performed(
            end=End(
                "running", "checking", said, again=True, data={"checks": {**seen, "said": said}}
            )
        )

    async def _cancelled(
        self,
        ctx: Context,
        number: int,
        checks: Any,
        kept: dict[str, Any],
        seen: dict[str, Any],
        now: float,
    ) -> Performed:
        """What is left of the checks was cancelled by GitHub. That is no failure of the
        change and nothing for an agent to repair: the jobs are started again after a
        while, a few times; then it is said as it is."""
        github = ctx.services.github
        names = ", ".join(checks.cancelled)
        count = f"{len(checks.cancelled)} of {checks.total} checks"
        reruns = int(kept.get("cancelled_reruns") or 0)
        first = float(kept.get("cancelled_at") or now)
        runs = [int(run) for run in checks.cancelled_runs]
        if reruns >= self.CANCELLED_RERUNS:
            why = f"They were started again {reruns} times and cancelled each time."
        elif not runs or github is None:
            why = "None of them is a job of GitHub Actions that can be started again."
        elif now - first < self.CANCELLED_SECONDS:
            said = (
                f"GitHub cancelled {count} on pull request #{number}: {names}. Nothing "
                "failed; they are started again in a few minutes."
            )
            return Performed(
                end=End(
                    "running",
                    "checking",
                    said,
                    again=True,
                    data={"checks": {**seen, "cancelled_at": first, "said": said}},
                )
            )
        else:
            try:
                await github.rerun_failed(str(ctx.data["repository"]), runs)
            except GitHubAppError as error:
                why = f"They could not be started again: {error}."
            else:
                said = (
                    f"GitHub had cancelled {count} on pull request #{number}: {names}. "
                    "Nothing failed; they were started again, waiting for them."
                )
                return Performed(
                    end=End(
                        "running",
                        "checking",
                        said,
                        again=True,
                        data={
                            "checks": {
                                "sha": seen["sha"],
                                # The time the checks are given starts anew with them.
                                "since": now,
                                "asked": now,
                                "total": checks.total,
                                "reran_at": now,
                                "cancelled_reruns": reruns + 1,
                                "said": said,
                            }
                        },
                    )
                )
        return self._ended(
            ctx,
            number,
            {
                **seen,
                "result": "failed",
                "said": f"GitHub cancelled {count} on pull request #{number}: {names}. "
                f"Nothing failed. {why}",
                "failed": list(checks.cancelled),
            },
        )

    @staticmethod
    def _ended(ctx: Context, number: int, kept: dict[str, Any]) -> Performed:
        passed = kept.get("result") == "passed"
        return Performed(
            outcome="passed" if passed else "failed",
            end=End(
                "succeeded" if passed else "failed",
                "checks_passed" if passed else "checks_failed",
                str(kept.get("said") or "")
                + ("" if passed else f" Pull request #{number} stays open; nothing is merged."),
                data={"checks": kept},
            ),
        )


class Rerun:
    """Start the failed jobs of GitHub Actions again, once for a commit: a check that
    passes the second time was not a failure of the change."""

    async def perform(self, ctx: Context) -> Performed:
        data = ctx.data
        found = _pull_request(data)
        github = ctx.services.github
        if found is None or github is None:
            return Performed(
                end=End("failed", "no_pull_request", "The run opened no pull request to check.")
            )
        number, sha = found
        checks = data.get("checks") or {}
        reran = [str(entry) for entry in data.get("reran") or []]
        runs = sorted(
            {int(job.get("run") or 0) for job in checks.get("jobs") or [] if isinstance(job, dict)}
            - {0}
        )
        why = None
        if checks.get("result") != "failed" or checks.get("sha") != sha:
            why = "No check of GitHub's failed on the pull request as it is."
        elif sha in reran:
            why = "The failed checks were run again once already, and failed again."
        elif not runs:
            why = "None of the failed checks is a job of GitHub Actions that can be run again."
        if why is None:
            try:
                await github.rerun_failed(str(data["repository"]), runs)
            except GitHubAppError as error:
                why = f"The failed checks could not be run again: {error}."
        if why is not None:
            return Performed(outcome="no", end=End("failed", "checks_failed", why))
        now = time.time()
        return Performed(
            outcome="again",
            end=End(
                "succeeded",
                "rerun",
                f"The failed checks of pull request #{number} were started again.",
                data={
                    "reran": [*reran, sha],
                    "checks": {"sha": sha, "since": now, "reran_at": now},
                },
            ),
        )


class FailedCheck:
    """Read what failed: the failing jobs' logs, cut to the failure, the files they name,
    and whether the same jobs fail on the branch the pull request is for. What is read is
    left as a note for the agent that repairs."""

    JOBS: Final = 3
    LOG_CHARACTERS: Final = 6000

    async def perform(self, ctx: Context) -> Performed:
        data = ctx.data
        found = _pull_request(data)
        github = ctx.services.github
        if found is None or github is None:
            return Performed(
                end=End("failed", "no_pull_request", "The run opened no pull request to check.")
            )
        number, sha = found
        repository = str(data["repository"])
        checks = data.get("checks") or {}
        said = str(checks.get("said") or f"GitHub's checks failed on pull request #{number}.")
        stays = f" Pull request #{number} stays open; nothing is merged."
        if checks.get("result") != "failed" or checks.get("sha") != sha:
            return Performed(
                end=End("failed", "checks_failed", "No failed check was found to read." + stays)
            )
        repairs = [entry for entry in data.get("repairs") or [] if isinstance(entry, dict)]
        try:
            rounds = max(
                0, min(int(ctx.params.get("rounds", REPAIR_ROUNDS)), REPAIR_ROUNDS_CEILING)
            )
        except (TypeError, ValueError):
            rounds = REPAIR_ROUNDS
        if len(repairs) >= rounds:
            tried = (
                f" They were repaired {len(repairs)} time{'s' if len(repairs) != 1 else ''}, "
                "which is as often as the flow allows."
                if repairs
                else ""
            )
            return Performed(end=End("failed", "checks_failed", said + tried + stays))
        jobs = [job for job in checks.get("jobs") or [] if isinstance(job, dict)]
        if not jobs:
            # Checks that did not finish, or that another service reports: no log to read.
            return Performed(
                end=End(
                    "failed",
                    "checks_failed",
                    said + " There is no failed job whose log could be read." + stays,
                )
            )
        base = str(data.get("base_branch") or "")
        also: set[str] = set()
        base_unread = onto = ""
        try:
            onto = await github.head_of(repository, base)
            on_base = await github.checks(repository, onto)
            also = set(on_base.failed)
        except GitHubAppError as error:
            base_unread = f"Whether they fail on {base} as well could not be read: {error}."
        own = [job for job in jobs if str(job.get("name")) not in also]
        # The change's own failures first; the ones that fail without it in a round, and
        # so a commit, of their own.
        chosen = (own or jobs)[: self.JOBS]
        not_the_changes = not own
        names = [str(job.get("name")) for job in chosen]
        read: list[dict[str, Any]] = []
        for job in chosen:
            entry: dict[str, Any] = {"name": str(job.get("name")), "log": "", "why": ""}
            if int(job.get("job") or 0) > 0:
                try:
                    log = await github.job_log(repository, int(job["job"]))
                    entry["log"] = checks_reading.cut(log, self.LOG_CHARACTERS)
                except GitHubAppError as error:
                    entry["why"] = str(error)
            else:
                entry["why"] = "it is not a job of GitHub Actions"
            try:
                entry["annotations"] = await github.check_annotations(
                    repository, int(job.get("check") or 0)
                )
            except GitHubAppError as error:
                entry["annotations"] = []
                entry["why"] = entry["why"] or str(error)
            read.append(entry)
        behind = await self._of_the_base(ctx, repository, sha, onto, read)
        if behind:
            return self._behind(data, number, sha, onto, base, names, behind)
        named = checks_reading.files(read)
        left = [str(job.get("name")) for job in jobs if str(job.get("name")) not in names]
        note = checks_reading.told(
            number,
            read,
            named,
            not_the_changes=not_the_changes,
            base=base,
            left=left,
            base_unread=base_unread,
        )
        whose = f", which fail on {base} as well" if not_the_changes else ""
        return Performed(
            outcome="read",
            end=End(
                "succeeded",
                "check_read",
                f"Read what failed on pull request #{number}: {', '.join(names)}{whose}. "
                f"Repair {len(repairs) + 1} of at most {rounds}.",
                data={
                    "failed_check": {
                        "sha": sha,
                        "jobs": read,
                        "files": named,
                        "not_the_changes": not_the_changes,
                        "on_base": sorted(also)[:20],
                        "left": left,
                    },
                    "repairs": [
                        *repairs,
                        {"sha": sha, "jobs": names, "not_the_changes": not_the_changes},
                    ],
                    "notes": _noted(ctx, note),
                },
            ),
        )

    @staticmethod
    async def _of_the_base(
        ctx: Context, repository: str, sha: str, onto: str, read: list[dict[str, Any]]
    ) -> list[str]:
        """The files the failures name that the branch has changed since the pull request
        parted from it, where the flow leads on from that and the run was not brought up
        to date for it before. An agent could not repair those: its checkout is the pull
        request alone."""
        updates = [entry for entry in ctx.data.get("updates") or [] if isinstance(entry, dict)]
        if (
            "behind" not in ctx.node.next
            or not onto
            or ctx.services.github is None
            or any(entry.get("for") == "checks" for entry in updates)
        ):
            return []
        try:
            moved = await ctx.services.github.moved(repository, sha, onto)
        except GitHubAppError:
            return []
        return checks_reading.of_the_base(read, moved)

    @staticmethod
    def _behind(
        data: dict[str, Any],
        number: int,
        sha: str,
        onto: str,
        base: str,
        names: list[str],
        files: list[str],
    ) -> Performed:
        updates = [entry for entry in data.get("updates") or [] if isinstance(entry, dict)]
        more = f" and {len(files) - 5} more" if len(files) > 5 else ""
        return Performed(
            outcome="behind",
            end=End(
                "succeeded",
                "behind",
                f"What failed on pull request #{number} ({', '.join(names)}) names files "
                f"{base} has changed since: {', '.join(files[:5])}{more}. GitHub checks both "
                f"together, so {base} is merged into the pull request first ({onto[:12]}), "
                "and what then still fails is repaired.",
                data={
                    "conflicts": {"sha": sha, "onto": onto, "files": files[:20]},
                    "updates": [*updates, {"sha": sha, "onto": onto, "for": "checks"}],
                },
            ),
        )


class Push:
    """Add a repair to the pull request the run opened, as one commit on top of it."""

    async def perform(self, ctx: Context) -> Performed:
        data = ctx.data
        found = _pull_request(data)
        github = ctx.services.github
        bundle = await _collected(ctx)
        if found is None or github is None or bundle is None:
            return Performed(
                end=End("failed", "no_pull_request", "There is no repair to add to a pull request.")
            )
        number, sha = found
        stays = f" Pull request #{number} stays open; nothing is merged."
        if data.get("base_sha") != sha:
            # The repair has to be made on the pull request as it stands: one made on
            # anything else is not put on top of it.
            return Performed(
                end=End(
                    "failed",
                    "push_failed",
                    "The repair was not made on the pull request as it stands." + stays,
                )
            )
        files = _changed_files(bundle)
        if not files:
            return Performed(
                end=End("failed", "push_failed", "The collected repair could not be read." + stays)
            )
        repairs = [entry for entry in data.get("repairs") or [] if isinstance(entry, dict)]
        last = repairs[-1] if repairs else {}
        jobs = [str(name) for name in last.get("jobs") or []]
        message = checks_reading.commit_message(
            number,
            jobs,
            not_the_changes=bool(last.get("not_the_changes")),
            base=str(data.get("base_branch") or ""),
        )
        try:
            made = await github.push(
                str(data["repository"]),
                branch=str(data["branch"]),
                parent=sha,
                message=message,
                files=files,
            )
        except GitHubAppError as error:
            return Performed(
                end=End(
                    "failed",
                    "push_failed",
                    f"The repair could not be added to pull request #{number}: {error}." + stays,
                )
            )
        opened = {**(data.get("pull_request") or {}), "sha": made}
        item_id = await asyncio.to_thread(ctx.services.runs.item_of, ctx.item.run_id)
        if ctx.services.backlog is not None and item_id is not None:
            await asyncio.to_thread(
                functools.partial(
                    ctx.services.backlog.note_facts, item_id, {"pull_request": opened}
                )
            )
        return Performed(
            outcome="ok",
            end=End(
                "succeeded",
                "pushed",
                f"The repair of {', '.join(jobs) or 'the checks'} is on pull request "
                f"#{number} ({made[:12]}).",
                data={
                    "pull_request": opened,
                    # The checks of the new commit are waited for afresh.
                    "checks": {"sha": made},
                    "repairs": [*repairs[:-1], {**last, "commit": made}] if repairs else [],
                },
            ),
        )


def _in_conflict(number: int, base: str) -> Performed:
    """The run's pull request conflicts with the branch it is for. Where the flow leads
    on from that, the run brings it up to date; where it does not, the run ends here."""
    return Performed(
        outcome="conflicts",
        end=End(
            "failed",
            "conflicts",
            f"Pull request #{number} conflicts with {base}: GitHub cannot merge it as it "
            "stands. It is not merged and stays open.",
        ),
    )


class Conflicts:
    """Read how far the branch has moved on that the run's pull request conflicts with,
    and count the update: a run brings its pull request up to date so many times and no
    more. No model is asked."""

    async def perform(self, ctx: Context) -> Performed:
        data = ctx.data
        found = _pull_request(data)
        github = ctx.services.github
        if found is None or github is None:
            return Performed(
                end=End("failed", "no_pull_request", "The run opened no pull request to update.")
            )
        number, sha = found
        repository = str(data["repository"])
        base = str(data.get("base_branch") or "")
        stays = f" Pull request #{number} stays open; nothing is merged."
        updates = [entry for entry in data.get("updates") or [] if isinstance(entry, dict)]
        counted = updates_made(data)
        try:
            rounds = max(
                0, min(int(ctx.params.get("rounds", UPDATE_ROUNDS)), UPDATE_ROUNDS_CEILING)
            )
        except (TypeError, ValueError):
            rounds = UPDATE_ROUNDS
        if data.get("update_rounds"):
            # One more was given to the run as it was taken up by hand.
            rounds = min(max(rounds, int(data["update_rounds"])), UPDATE_ROUNDS_CEILING)
        if counted >= rounds:
            tried = (
                f" It was brought up to date {counted} "
                f"time{'s' if counted != 1 else ''}, which is as often as the flow "
                "allows."
                if counted
                else ""
            )
            return Performed(
                end=End(
                    "failed",
                    "conflicts",
                    f"Pull request #{number} conflicts with {base}.{tried}{stays}",
                )
            )
        try:
            onto = await github.head_of(repository, base)
            behind = await github.ahead(repository, sha, onto)
        except GitHubAppError as error:
            return Performed(
                end=End(
                    "failed",
                    "conflicts",
                    f"Pull request #{number} conflicts with {base}, and how far {base} "
                    f"has moved on could not be read: {error}.{stays}",
                )
            )
        commits = f"{behind} commit{'s' if behind != 1 else ''}"
        return Performed(
            outcome="read",
            end=End(
                "succeeded",
                "behind",
                f"Pull request #{number} conflicts with {base}, which has moved on by "
                f"{commits} since ({onto[:12]}). It is brought up to date: update "
                f"{counted + 1} of at most {rounds}.",
                data={
                    "conflicts": {"sha": sha, "onto": onto, "behind": behind},
                    "updates": [*updates, {"sha": sha, "onto": onto}],
                },
            ),
        )


class PushUpdate:
    """Add the update to the pull request the run opened: one commit that merges the
    branch it is for into it, as the run's sandbox merged it."""

    async def perform(self, ctx: Context) -> Performed:
        data = ctx.data
        found = _pull_request(data)
        github = ctx.services.github
        bundle = await _collected(ctx)
        update = data.get("update") if isinstance(data.get("update"), dict) else None
        if found is None or github is None or bundle is None or update is None:
            return Performed(
                end=End("failed", "no_pull_request", "There is no update to add to a pull request.")
            )
        number, sha = found
        base = str(data.get("base_branch") or "")
        onto = str(update.get("onto") or "")
        stays = f" Pull request #{number} stays open; nothing is merged."
        if update.get("from") != sha or data.get("base_sha") != onto or bundle.get("base") != onto:
            # It has to be the pull request as it stands, merged with the branch as it
            # was fetched: anything else is not put on top of it.
            return Performed(
                end=End(
                    "failed",
                    "push_failed",
                    "The update was not made on the pull request as it stands." + stays,
                )
            )
        files = _changed_files(bundle)
        if not files:
            return Performed(
                end=End("failed", "push_failed", "The collected update could not be read." + stays)
            )
        conflicted = [str(path) for path in update.get("conflicts") or []]
        marked = _still_marked(files, conflicted)
        if marked:
            return Performed(
                end=End(
                    "failed",
                    "push_failed",
                    f"{', '.join(marked[:8])} still "
                    f"{'carries' if len(marked) == 1 else 'carry'} the marks git left "
                    f"where {base} and the pull request met: the conflict is not "
                    "resolved, and nothing is added." + stays,
                )
            )
        count = int(update.get("count") or len(conflicted))
        branch = str(data["branch"])
        resolved = (
            f"Both had changed {count} file{'s' if count != 1 else ''}; the conflicts "
            "are resolved in this commit:\n" + "\n".join(f"- {path}" for path in conflicted[:50])
            if count
            else "Nothing conflicted."
        )
        message = (
            f"Merge {base} into {branch}\n\nPull request #{number} is brought up to date "
            f"with {base} ({onto[:12]}). {resolved}"
        )
        try:
            made = await github.push(
                str(data["repository"]),
                branch=branch,
                parent=sha,
                message=message,
                files=files,
                merged=onto,
            )
        except GitHubAppError as error:
            return Performed(
                end=End(
                    "failed",
                    "push_failed",
                    f"The update could not be added to pull request #{number}: {error}." + stays,
                )
            )
        opened = {**(data.get("pull_request") or {}), "sha": made}
        item_id = await asyncio.to_thread(ctx.services.runs.item_of, ctx.item.run_id)
        if ctx.services.backlog is not None and item_id is not None:
            await asyncio.to_thread(
                functools.partial(
                    ctx.services.backlog.note_facts, item_id, {"pull_request": opened}
                )
            )
        updates = [entry for entry in data.get("updates") or [] if isinstance(entry, dict)]
        last = updates[-1] if updates else {}
        how = (
            f"with the conflicts in {count} file{'s' if count != 1 else ''} resolved"
            if count
            else "nothing conflicted"
        )
        return Performed(
            outcome="ok",
            end=End(
                "succeeded",
                "up_to_date",
                f"Pull request #{number} holds {base} as it is now ({onto[:12]}), {how} "
                f"({made[:12]}). GitHub's checks are waited for again.",
                data={
                    "pull_request": opened,
                    # The checks of the new commit are waited for afresh.
                    "checks": {"sha": made},
                    "update": None,
                    "updates": [*updates[:-1], {**last, "commit": made}] if updates else [],
                },
            ),
        )


class Merge:
    """Merge the pull request the run opened, as it stood when GitHub's checks passed it.
    Where the flow says so, it waits for the administrator's word first, unless the
    project is set to merge by itself."""

    # What the run waits with once the checks are green and the word is the administrator's.
    WAIT: Final = ("checks_passed", "")

    async def perform(self, ctx: Context) -> Performed:
        data = ctx.data
        found = _pull_request(data)
        github = ctx.services.github
        if found is None or github is None:
            return Performed(
                end=End("failed", "no_pull_request", "The run opened no pull request to merge.")
            )
        number, sha = found
        stands = await _stands(ctx, number)
        gone = await _outside(ctx, number, sha, stands, outcome="ok")
        if gone is not None:
            return gone
        checks = data.get("checks") or {}
        if checks.get("result") != "passed" or checks.get("sha") != sha:
            # The rules of a flow see to it; this holds whatever a flow says.
            return Performed(
                end=End(
                    "failed",
                    "not_checked",
                    f"GitHub's checks have not passed pull request #{number}: it is not merged.",
                )
            )
        base = data.get("base_branch")
        if stands is not None and stands.head and stands.head != sha:
            # What the checks passed is not what the branch holds now.
            return Performed(
                end=End(
                    "failed",
                    "moved",
                    f"Pull request #{number} holds commits the platform did not write: it "
                    f"is at {stands.head[:12]}, and GitHub's checks passed {sha[:12]}. It "
                    "is not merged and stays open.",
                )
            )
        if stands is not None and stands.conflicts and ctx.node.next.get("conflicts"):
            # The flow brings it up to date: nobody is asked about what cannot be merged.
            return _in_conflict(number, str(base or ""))
        by_itself = (await without_asking_of(ctx.services, data)).get("merge_unasked")
        # What is not in order is never merged without a word, whatever the project
        # says: what nothing checked, what a person asked to be changed, what GitHub
        # cannot merge as it stands, and what cannot be read.
        doubts: list[str] = []
        if not int(checks.get("total") or 0):
            doubts.append("GitHub ran no checks on it")
        if stands is None:
            doubts.append("how it stands on GitHub could not be read")
        # What GitHub itself says of the pull request as it stands.
        standing: list[str] = []
        if stands is not None:
            if stands.changes_requested:
                standing.append(
                    f"{', '.join(stands.changes_requested)} asked for changes on GitHub"
                )
            if stands.draft:
                standing.append("it is a draft")
            if stands.conflicts:
                standing.append(f"it conflicts with {base}")
        doubts += standing
        if standing and not ctx.params.get("word"):
            # A flow that merges without a word has nobody to ask: it does not merge.
            return Performed(
                end=End(
                    "failed",
                    "not_in_order",
                    f"Pull request #{number} is not merged: {'; '.join(standing)}. It stays open.",
                )
            )
        if ctx.params.get("word") and (doubts or not by_itself):
            said = data.get("decided_at") == self.WAIT[0] and data.get("merge_asked") == sha
            if not (said and data.get("decision") == "publish"):
                found_out = str(
                    checks.get("said") or f"GitHub's checks passed pull request #{number}."
                )
                why = (
                    f" It is not merged by itself: {'; '.join(doubts)}."
                    if doubts and by_itself
                    else ""
                )
                return Performed(
                    end=End(
                        "waiting",
                        self.WAIT[0],
                        wait=(
                            self.WAIT[0],
                            f"{found_out}{why} Merge it into {base}, or leave it open.",
                        ),
                        data={"merge_asked": sha},
                    )
                )
        # At the moment of merging, not when the checks were first read: hours may lie
        # between, and a check that was run again or added since counts.
        try:
            now = await github.checks(str(data["repository"]), sha)
        except GitHubAppError as error:
            return Performed(
                end=End(
                    "failed",
                    "not_checked",
                    f"GitHub's checks on pull request #{number} could not be read again "
                    f"before merging: {error} It is not merged and stays open.",
                )
            )
        green = now.state == "passed" or (now.state == "none" and not int(checks.get("total") or 0))
        if not green:
            names = ", ".join(now.failed or now.pending) or "none has appeared"
            how = (
                f"{len(now.failed)} of {now.total} checks are red now: {names}"
                if now.state == "failed"
                else f"{len(now.pending)} of {now.total} checks are running again: {names}"
                if now.state == "pending"
                else "its checks are gone"
            )
            # Back to waiting for the checks, where the flow leads there; what is red
            # is then repaired like any red check.
            return Performed(
                outcome="changed",
                end=End(
                    "failed",
                    "not_checked",
                    f"Pull request #{number} was green when its checks were read and is "
                    f"not any more: {how}. It is not merged and stays open.",
                    data={"checks": {"sha": sha}},
                ),
            )
        method = str(ctx.params.get("method") or "squash")
        try:
            made = await github.merge(
                str(data["repository"]),
                number,
                sha=sha,
                method=method,
                workflows=ctx.workflows_allowed(),
            )
        except GitHubAppError as error:
            if "conflict" in str(error).lower() and ctx.node.next.get("conflicts"):
                # GitHub had not said so when the pull request was read: it says so now.
                return _in_conflict(number, str(base or ""))
            return Performed(
                end=End(
                    "failed",
                    "merge_refused",
                    f"Pull request #{number} was not merged: {error}. It stays open.",
                )
            )
        merged = {**(data.get("pull_request") or {}), "merged": made or True}
        item_id = await asyncio.to_thread(ctx.services.runs.item_of, ctx.item.run_id)
        if ctx.services.backlog is not None and item_id is not None:
            await asyncio.to_thread(
                functools.partial(
                    ctx.services.backlog.note_facts, item_id, {"pull_request": merged}, state="done"
                )
            )
        return Performed(
            outcome="ok",
            end=End(
                "succeeded",
                "merged",
                f"Pull request #{number} is merged into {data.get('base_branch')}.",
                data={"pull_request": merged},
            ),
        )


def merges_after(document: Document, node: Node, *, by_itself: bool = False) -> bool:
    """Whether the flow, going on from this task, comes to one that merges. A merge that
    waits for the administrator's word first counts only where ``by_itself`` says the
    project lets it merge without."""
    seen: set[str] = set()
    todo = [target for target in node.next.values() if target]
    while todo:
        current = document.node(todo.pop())
        if current is None or current.id in seen or current.task not in TASKS:
            continue
        seen.add(current.id)
        if TASKS[current.task].merges and (by_itself or not current.params.get("word")):
            return True
        todo += [target for target in current.next.values() if target]
    return False


# --- after the merge: deployed on staging, and what staging then shows -------------------


def _merge_commit(data: dict[str, Any]) -> tuple[int, str] | None:
    """The pull request the run merged, as its number and the commit the merge made."""
    pull = data.get("pull_request") or {}
    number, made = pull.get("number"), pull.get("merged")
    if isinstance(number, int) and isinstance(made, str) and len(made) >= 7:
        return number, made
    return None


class Deployed:
    """Bring what the run merged to the project's staging and wait until it runs there.
    Argo CD and GitHub are read from time to time; no sandbox runs meanwhile and no
    model is asked.

    Where the project says how a merge reaches its staging, the platform does it: it
    starts the workflow that builds what was merged and follows its run, writes the
    version that was built to the file that deploys staging (or waits for what writes
    it), and asks Argo CD to synchronize where the project says it may. One build
    serves every run whose merge it holds: a run follows a build that is under way
    before it asks for one. Where the project says nothing, the platform only waits,
    and says for what."""

    POLL_SECONDS: Final = 30
    # A rollout passes through "Degraded" where a pod starts late: it is said only once
    # the application has been so for this long.
    DEGRADED_SECONDS: Final = 180
    # How long a build that was asked for may take to show among its workflow's runs;
    # for twice as long one asking holds for every run that waits for that commit.
    APPEAR_SECONDS: Final = 300
    # After the failed jobs of a build were started again GitHub still shows how it
    # ended before, for a moment.
    RERUN_SECONDS: Final = 60
    # How long Argo CD may take to read a version that was written for it.
    PIN_SECONDS: Final = 600
    # How many of the workflow's latest runs are asked whether they hold the merge.
    CANDIDATES: Final = 10
    # The builds this process asked for: repository, workflow and commit, and when.
    ASKED: ClassVar[dict[tuple[str, str, str], float]] = {}

    async def perform(self, ctx: Context) -> Performed:
        data = ctx.data
        found = _merge_commit(data)
        if found is None:
            return Performed(
                end=End(
                    "failed",
                    "not_merged",
                    "The run merged no pull request, or GitHub did not say which commit the "
                    "merge made: its deployment cannot be followed.",
                )
            )
        number, made = found
        merged = f"Pull request #{number} is merged into {data.get('base_branch')}."
        staging, github = ctx.services.staging, ctx.services.github
        project = str(data.get("project") or "")
        environment = None
        if staging is not None and project:
            try:
                environment = await asyncio.to_thread(staging.environment, project)
            except Exception:  # noqa: BLE001 - a project that is gone has no staging
                environment = None
        if environment is None or staging is None or github is None:
            # No staging is named: the run ends where it ended before there was this task.
            return Performed(
                outcome="none",
                end=End(
                    "succeeded",
                    "merged",
                    f"{merged} The project names no staging, so where it is deployed is "
                    "not followed.",
                ),
            )
        name = str(environment["application"])
        kept = dict(data.get("deployment") or {})
        if kept.get("commit") != made:
            kept = {"commit": made}
        if kept.get("result") == "deployed":
            # Asked again after it was deployed (the launcher started anew): as it was.
            return Performed(
                outcome="deployed", end=End("succeeded", "deployed", str(kept.get("said") or ""))
            )
        now = time.time()
        since = float(kept.get("since") or now)
        kept["since"] = since
        if kept.get("asked") and now - float(kept["asked"]) < self.POLL_SECONDS:
            return Performed(end=End("running", "deploying", kept.get("said"), again=True))
        kept["asked"] = now
        # How the merge reaches staging, where the project says so. Nothing leaves a
        # run of the evaluation lab.
        release = None if ctx.dry else environment.get("release")
        minutes = max(
            5,
            min(
                int((release or {}).get("minutes") or ctx.params.get("minutes") or DEPLOY_MINUTES),
                DEPLOY_MINUTES_CEILING,
            ),
        )
        late = now - since >= minutes * 60

        def stopped(outcome: str, said: str) -> Performed:
            # Something on the way to staging that waiting does not cure.
            return Performed(
                end=End(
                    "failed",
                    outcome,
                    f"{merged} It does not run on staging: {said} Nothing is rolled "
                    "back; the bug's issue stands as the merge left it.",
                    data={"deployment": {**kept, "said": said, "stands": outcome}},
                )
            )

        def waiting(said: str, stands: str) -> Performed:
            if late:
                return Performed(
                    end=End(
                        "failed",
                        "not_deployed",
                        f"{merged} After {minutes} minutes it does not run on staging: "
                        f"{said} Nothing is rolled back; the bug's issue stands as the "
                        "merge left it.",
                        data={"deployment": {**kept, "said": said, "stands": stands}},
                    )
                )
            return Performed(
                end=End(
                    "running",
                    "deploying",
                    said,
                    again=True,
                    data={"deployment": {**kept, "said": said, "stands": stands}},
                )
            )

        try:
            read = await staging.read(project, target=True)
        except StagingUnknown as error:
            return waiting(f"Argo CD could not be read just now: {error}", "unread")
        runs = argo.said(read)
        try:
            live = bool(read.get("commit")) and await github.holds(
                str(data["repository"]), made, str(read["commit"])
            )
            target = read.get("target") or {}
            would = bool(target.get("commit")) and await github.holds(
                str(data["repository"]), made, str(target["commit"])
            )
        except GitHubAppError as error:
            return waiting(
                f"Staging runs {runs}. Whether that holds the merge could not be asked of "
                f"GitHub just now: {error}",
                "unread",
            )
        health, sync = str(read.get("health") or ""), str(read.get("sync") or "")
        busy = read.get("operation") == "Running"
        if live:
            if health != "Degraded":
                kept.pop("degraded", None)
            # What only waits to be removed keeps nothing of the merge from running, and
            # whether it is removed is the administrator's.
            left = len(read.get("left_over") or [])
            if health == "Healthy" and (sync == "Synced" or left) and not busy:
                said = (
                    f"{name} runs {read.get('version')}, which holds pull request #{number}. "
                    + (
                        "Everything it installs is synchronized and healthy; Argo CD says "
                        f"{sync} for {left} {'part' if left == 1 else 'parts'} that only "
                        f"{'waits' if left == 1 else 'wait'} to be removed."
                        if left
                        else "It is synchronized and healthy."
                    )
                )
                done = {
                    **kept,
                    "result": "deployed",
                    "said": said,
                    "stands": "deployed",
                    "version": read.get("version"),
                    "revision": read.get("revision"),
                    "at": now,
                }
                staged = {
                    key: read.get(key)
                    for key in (
                        "application",
                        "revision",
                        "sync",
                        "health",
                        "version",
                        "tags",
                        "commit",
                        "own",
                    )
                }
                return Performed(
                    outcome="deployed",
                    end=End(
                        "succeeded",
                        "deployed",
                        said,
                        data={"deployment": done, "staging": {**staged, "said": argo.said(read)}},
                    ),
                )
            if not would and release is not None:
                # It runs what was merged, and what deploys staging does not name it:
                # the next synchronization would take it back.

                def unkept(outcome: str, said: str) -> Performed:
                    return Performed(
                        end=End(
                            "failed",
                            outcome,
                            f"{merged} {name} runs {read.get('version')}, which holds it, "
                            f"and it will not stay there: {said} Nothing is rolled back; "
                            "the bug's issue stands as the merge left it.",
                            data={"deployment": {**kept, "said": said, "stands": outcome}},
                        )
                    )

                if not kept.get("pinned"):
                    # Its version is written there as after a merge. The build that made
                    # it is found among the workflow's runs before one is asked for.
                    return await self._release(
                        ctx, kept, release, number, made, target, name, runs, waiting, unkept
                    )
                # What the platform wrote there is gone again.
                gone = await self._replaced(github, release, kept["pinned"], target)
                if gone is not None:
                    return unkept("not_pinned", gone)
            if health == "Degraded":
                first = float(kept.setdefault("degraded", now))
                parts = "; ".join(read.get("unhealthy") or []) or "Argo CD names no part"
                if now - first >= self.DEGRADED_SECONDS:
                    return Performed(
                        end=End(
                            "failed",
                            "unhealthy",
                            f"{merged} {name} runs {read.get('version')}, which holds it, "
                            f"and is not healthy: {parts}. Nothing is rolled back: that is "
                            "yours.",
                            data={
                                "deployment": {
                                    **kept,
                                    "result": "unhealthy",
                                    "stands": "unhealthy",
                                    "said": parts,
                                    "version": read.get("version"),
                                }
                            },
                        )
                    )
                return waiting(
                    f"{name} runs {read.get('version')}, which holds the merge, and is "
                    f"not healthy yet: {parts}.",
                    "not_healthy",
                )
            if busy and health == "Healthy":
                # Everything of it is up, and Argo CD is not done: it says what it waits for.
                what = str(read.get("operation_said") or "").rstrip(". ")
                return waiting(
                    f"{name} runs {read.get('version')}, which holds the merge, and Argo CD "
                    f"has not finished synchronizing it{': ' + what if what else ''}.",
                    "syncing",
                )
            return waiting(
                f"{name} runs {read.get('version')}, which holds the merge; it is "
                f"{sync or 'not synchronized'} and {health or 'of unknown health'}.",
                "not_healthy",
            )
        if not read.get("commit"):
            tags = ", ".join(read.get("tags") or []) or "none"
            if len(read.get("tags") or []) > 1:
                return waiting(
                    f"{name} is changing over: its own images carry the tags {tags}.",
                    "not_healthy",
                )
            return waiting(
                f"What runs on {name} does not say which commit it was built from (its own "
                f"images carry the tag {tags}), so it cannot be told whether it holds the "
                "merge.",
                "untold",
            )
        if not would and release is not None:
            return await self._release(
                ctx, kept, release, number, made, target, name, runs, waiting, stopped
            )
        if not would:
            wanted = ", ".join(target.get("tags") or []) or "no tag of its own"
            return waiting(
                f"Staging runs {runs}. What {name} would install ({wanted}) does not hold "
                "the merge yet: its image is not built, or its tag is not written to what "
                "deploys staging.",
                "not_built",
            )
        ready = f"What {name} would install ({target.get('tags', [''])[0]}) holds the merge"
        if busy:
            return waiting(f"{ready}, and Argo CD is synchronizing it.", "syncing")
        if read.get("automated"):
            return waiting(f"{ready}; Argo CD synchronizes it by itself.", "not_synced")
        if not environment["syncs"]:
            return waiting(
                f"{ready}, and nothing synchronizes it: Argo CD does it when it is told, "
                "and the project does not let the platform ask. Synchronize it, or let "
                "the platform, on the project's page under Staging.",
                "not_synced",
            )
        tag = str(target.get("tags", [""])[0])
        if kept.get("synced") == tag or ctx.dry:
            return waiting(f"{ready}; Argo CD was asked to synchronize it.", "syncing")
        try:
            await staging.sync(project)
        except StagingUnknown as error:
            return waiting(
                f"{ready}, and Argo CD could not be asked to synchronize it: {error}",
                "not_synced",
            )
        kept["synced"] = tag
        return waiting(f"{ready}; Argo CD was asked to synchronize it.", "syncing")

    async def _release(
        self,
        ctx: Context,
        kept: dict[str, Any],
        release: dict[str, Any],
        number: int,
        made: str,
        target: dict[str, Any],
        name: str,
        runs: str,
        waiting: Callable[[str, str], Performed],
        stopped: Callable[[str, str], Performed],
    ) -> Performed:
        """What staging would install does not hold the merge: build what was merged,
        then have its version written to what deploys staging."""
        github = ctx.services.github
        assert github is not None  # the caller ends without one
        data = ctx.data
        repository = str(data["repository"])
        base = str(data.get("base_branch") or "main")
        workflow = str(release["workflow"])
        build = dict(kept.get("build") or {})
        kept["build"] = build
        try:
            if build.get("result") != "built":
                unbuilt = await self._build(
                    github, build, release, repository, base, made, runs, waiting, stopped
                )
                if unbuilt is not None:
                    return unbuilt
        except GitHubAppError as error:
            return waiting(
                f"Staging runs {runs}. The build of what was merged ({workflow}) could "
                f"not be asked about just now: {error}",
                "unread",
            )
        return await self._pin(
            github, kept, release, repository, base, number, target, name, waiting, stopped
        )

    async def _build(
        self,
        github: GitHubApp,
        build: dict[str, Any],
        release: dict[str, Any],
        repository: str,
        base: str,
        made: str,
        runs: str,
        waiting: Callable[[str, str], Performed],
        stopped: Callable[[str, str], Performed],
    ) -> Performed | None:
        """Find or start the run of the project's workflow that builds a commit which
        holds the merge, and follow it. None once it is built: ``build`` then names the
        commit."""
        workflow = str(release["workflow"])
        now = time.time()
        if not build.get("run"):
            passed = [str(sha) for sha in build.get("not") or []]
            asked = float(build.get("asked") or 0)
            for run in (await github.workflow_runs(repository, workflow))[: self.CANDIDATES]:
                ours = bool(asked) and run.created_at >= asked - 60
                if run.head_sha in passed:
                    continue
                if run.status == "completed" and run.conclusion != "success" and not ours:
                    # How somebody else's build ended badly is theirs to look at.
                    continue
                if await github.holds(repository, made, run.head_sha):
                    build.update(run=run.id, commit=run.head_sha, url=run.url)
                    break
                passed.append(run.head_sha)
            build["not"] = passed[-20:]
        if not build.get("run"):
            head, asked = str(build.get("head") or ""), float(build.get("asked") or 0)
            if not head:
                head = await github.head_of(repository, base)
                key = (repository, workflow, head)
                before = self.ASKED.get(key)
                if before is not None and now - before < self.APPEAR_SECONDS * 2:
                    # Another run of the platform's asked for this very build.
                    build.update(head=head, asked=before)
                else:
                    try:
                        await github.start_workflow(
                            repository, workflow, ref=base, inputs=release.get("inputs") or {}
                        )
                    except GitHubAppError as error:
                        return stopped(
                            "not_built",
                            f"The workflow {workflow} of {repository} could not be started "
                            f"on {base} to build what was merged: {error}.",
                        )
                    self.ASKED[key] = now
                    build.update(head=head, asked=now)
                return waiting(
                    f"Staging runs {runs}. The workflow {workflow} was started on {base} at "
                    f"{head[:7]} to build what was merged.",
                    "building",
                )
            if now - asked >= self.APPEAR_SECONDS:
                return stopped(
                    "not_built",
                    f"The workflow {workflow} was started on {base} at {head[:7]}, and "
                    f"{self.APPEAR_SECONDS // 60} minutes later GitHub shows no run of it.",
                )
            return waiting(
                f"Staging runs {runs}. The workflow {workflow} was started on {base} at "
                f"{head[:7]}; GitHub has not listed its run yet.",
                "building",
            )
        run = await github.workflow_run(repository, int(build["run"]))
        short = run.head_sha[:7]
        where = f" ({run.url})" if run.url else ""
        reran = float(build.get("reran") or 0)
        if run.status != "completed" or (reran and now - reran < self.RERUN_SECONDS):
            return waiting(
                f"Staging runs {runs}. {workflow} is building {short}, which holds the "
                f"merge{where}.",
                "building",
            )
        if run.conclusion == "success":
            build.update(result="built", commit=run.head_sha)
            return None
        ended = run.conclusion or "not said how"
        if reran:
            return stopped(
                "not_built",
                f"{workflow} ended as {ended} on {short}, also after its failed jobs were "
                f"started again{where}.",
            )
        try:
            await github.rerun_failed(repository, [run.id])
        except GitHubAppError as error:
            return stopped(
                "not_built",
                f"{workflow} ended as {ended} on {short}{where}, and its failed jobs could "
                f"not be started again: {error}.",
            )
        build["reran"] = now
        return waiting(
            f"Staging runs {runs}. {workflow} ended as {ended} on {short}; its failed jobs "
            f"were started again{where}.",
            "building",
        )

    async def _pin(
        self,
        github: GitHubApp,
        kept: dict[str, Any],
        release: dict[str, Any],
        repository: str,
        base: str,
        number: int,
        target: dict[str, Any],
        name: str,
        waiting: Callable[[str, str], Performed],
        stopped: Callable[[str, str], Performed],
    ) -> Performed:
        """The merge is built: have the version that was built written to what deploys
        staging. The platform writes it where the project says so, and never a version
        from before the one that stands there."""
        build = kept["build"]
        commit = str(build["commit"])
        tags = [str(tag) for tag in target.get("tags") or []]
        stands = ", ".join(tags) or "no tag of its own"
        if release.get("writer") != "platform":
            return waiting(
                f"{commit[:7]} is built and holds the merge. What {name} would install "
                f"({stands}) does not name it yet: the project says something else than "
                "the platform writes it there.",
                "not_pinned",
            )
        file = f"{release.get('file')} of {release.get('repository')}"
        was = argo.commit_of(tags)
        old = tags[0] if tags else ""
        if was is None and len(tags) > 1:
            # Several versions stand there, each naming a commit: the images of a build
            # are written one by one by something else that updates them as they arrive
            # (Argo CD Image Updater does), or a writing stopped halfway. The one that is
            # not the build's is moved; the next reading says what is left.
            named = {tag: argo.commit_of([tag]) for tag in tags}
            behind = [tag for tag in tags if not commit.startswith(str(named[tag] or "?"))]
            if all(named.values()) and behind:
                old, was = behind[0], named[behind[0]]
        if was is None:
            return stopped(
                "not_pinned",
                f"{commit[:7]} is built and holds the merge. What {name} would install "
                f"carries {stands}: the platform writes a version only where the project's "
                "own images carry one tag and it names a commit.",
            )
        # As the version that stands there names its commit, or as the project says the
        # workflow names what it built.
        form = str(release.get("form") or "same")
        prefix = old[: len(old) - len(was)] if form == "same" else "" if form == "plain" else form
        tag = prefix + commit[: len(was)]
        now = time.time()
        pinned = kept.get("pinned") or {}
        moved = [str(one) for one in pinned.get("over") or []]
        if pinned.get("tag") == tag and (len(tags) == 1 or old in moved):
            gone = await self._replaced(github, release, pinned, target)
            if gone is not None:
                return stopped("not_pinned", gone)
            wrote = f"{tag} was written to {file} ({str(pinned.get('commit') or '')[:8]})"
            if now - float(pinned.get("at") or now) < self.PIN_SECONDS:
                return waiting(f"{wrote}; Argo CD has not read it yet.", "pinning")
            return stopped(
                "not_pinned",
                f"{wrote}, and {self.PIN_SECONDS // 60} minutes later {name} would still "
                f"install {old}: that file is not what names its version.",
            )
        try:
            if not await github.holds(repository, was, commit):
                return stopped(
                    "not_pinned",
                    f"What {name} would install ({old}) is not from before {commit[:7]} on "
                    f"{base}. Nothing is written: staging is not moved back.",
                )
            made, places = await github.replace_in_file(
                str(release.get("repository")),
                branch=str(release.get("branch")),
                path=str(release.get("file")),
                old=old,
                new=tag,
                message=f"build: staging runs {tag} ({repository}#{number})",
            )
        except GitHubAppError as error:
            if " 409" in str(error):
                # Somebody wrote the file in the same moment: it is read again.
                return waiting(
                    f"{commit[:7]} is built. {file} changed while {tag} was written to "
                    "it; it is read again.",
                    "pinning",
                )
            return stopped(
                "not_pinned",
                f"{commit[:7]} is built and holds the merge, and {tag} could not be "
                f"written to {file}: {error}.",
            )
        if made is None:
            since = float(kept.setdefault("moving", now))
            if len(tags) > 1 and now - since < self.PIN_SECONDS:
                # Whatever else writes the versions there wrote this one meanwhile.
                return waiting(
                    f"{commit[:7]} is built. What {name} would install carries {stands}, "
                    f"and {file} names {old} no more: something else is writing {tag} "
                    "there; it is read again.",
                    "pinning",
                )
            if now - since < self.PIN_SECONDS and await self._names(github, release, tag):
                # Something else (Argo CD Image Updater, a workflow of the project) wrote
                # the build's own version there before the platform came to it: what is
                # left is for Argo CD to read it.
                return waiting(
                    f"{commit[:7]} is built. {file} names {tag} already, written there by "
                    f"something else; {name} would still install {old}: Argo CD has not "
                    "read it yet.",
                    "pinning",
                )
            return stopped(
                "not_pinned",
                f"{commit[:7]} is built and holds the merge. {file} does not name {old}, "
                f"which {name} would install: nothing was written.",
            )
        kept["pinned"] = {
            "tag": tag,
            "commit": made,
            "at": now,
            "places": places,
            # Which versions it was written over, where more than one stood there.
            "over": [*(moved if pinned.get("tag") == tag else []), old],
        }
        return waiting(
            f"{commit[:7]} is built. {tag} was written to {file} in "
            f"{places} place{'s' if places != 1 else ''} ({made[:8]}).",
            "pinning",
        )

    @staticmethod
    async def _names(github: GitHubApp, release: dict[str, Any], tag: str) -> bool:
        """Whether the file that deploys staging names a version now; not where GitHub
        could not be asked."""
        try:
            holds, _change = await github.file_names(
                str(release.get("repository")),
                branch=str(release.get("branch")),
                path=str(release.get("file")),
                text=tag,
            )
        except GitHubAppError:
            return False
        return holds

    async def _replaced(
        self,
        github: GitHubApp,
        release: dict[str, Any],
        pinned: dict[str, Any],
        target: dict[str, Any],
    ) -> str | None:
        """The version the platform wrote no longer stands in the file that deploys
        staging: who replaced it and with what, in a sentence. None while it stands
        there, and where GitHub could not be asked."""
        tag = str(pinned.get("tag") or "")
        try:
            holds, change = await github.file_names(
                str(release.get("repository")),
                branch=str(release.get("branch")),
                path=str(release.get("file")),
                text=tag,
            )
        except GitHubAppError:
            return None
        if holds or change is None or change.commit == pinned.get("commit"):
            return None
        after = change.at - float(pinned.get("at") or 0)
        when = (
            ""
            if not change.at or after < 0
            else f" {round(after)} seconds later"
            if after < 120
            else f" {round(after / 60)} minutes later"
        )
        stands = ", ".join(str(one) for one in target.get("tags") or []) or "another version"
        file = f"{release.get('file')} of {release.get('repository')}"
        return (
            f"{tag} was written to {file} ({str(pinned.get('commit') or '')[:8]}), and "
            f"{change.author or 'somebody'} replaced it{when} with {stands} "
            f"({change.commit[:8]}). Two things write that version, and the next "
            "synchronization takes staging back. Let the other one accept the versions "
            f"{release.get('workflow')} publishes, or let only one of them write."
        )


class StagingResult:
    """Say on the bug what staging showed once the fix was deployed. Gone: a comment
    that names the pull request and the version, and the bug stands as fixed and
    verified. Still there: the issue is opened again with what the script said, the
    queue the run is of is held, and the run ends as failed. Not to be told: nothing is
    written, and the bug stays fixed, unconfirmed."""

    async def perform(self, ctx: Context) -> Performed:
        data = ctx.data
        check = data.get("staging_check") or {}
        outcome = str(check.get("outcome") or "")
        pull = data.get("pull_request") or {}
        number = pull.get("number")
        issue = (data.get("issue") or {}).get("number")
        version = str((data.get("deployment") or {}).get("version") or "")
        name = str((data.get("staging") or {}).get("application") or "staging")
        why = " ".join(str(check.get("why") or "").split())[:600]
        github = ctx.services.github
        if outcome not in ("gone", "shows", "unsure"):
            return Performed(
                end=End("failed", "not_checked", "Staging was not asked about the fix.")
            )
        fact = {
            "outcome": outcome,
            "why": why,
            "version": version,
            "pull": number,
            "run": str(ctx.item.run_id),
            "at": datetime.now(UTC).isoformat(),
        }
        item_id = await asyncio.to_thread(ctx.services.runs.item_of, ctx.item.run_id)

        async def note() -> None:
            if ctx.services.backlog is not None and item_id is not None:
                await asyncio.to_thread(
                    ctx.services.backlog.note_facts, item_id, {"staging_check": fact}
                )

        if data.get("decided_at") == "issue_untold" and data.get("decision") == "discard":
            # Asked after the issue could not be written to: the administrator leaves it.
            await note()
            return Performed(
                end=End(
                    "succeeded" if outcome == "gone" else "failed",
                    "verified" if outcome == "gone" else "still_shows",
                    f"Staging was asked about the fix ({name}, {version}): {why} The issue "
                    "was not told, as the administrator said.",
                )
            )
        if outcome == "unsure":
            await note()
            return Performed(
                outcome="ok",
                end=End(
                    "succeeded",
                    "unconfirmed",
                    f"Pull request #{number} is merged and runs on {name} ({version}). "
                    f"Whether the bug still shows there could not be told: {why} The bug "
                    "stays fixed, not verified.",
                ),
            )
        marker = f"<!-- engineering-control:staging-check:{ctx.item.run_id} -->"
        if outcome == "gone":
            body = (
                f"Fixed and verified on staging.\n\n"
                f"- Fixed by pull request #{number}.\n"
                f"- {name} runs `{version}`, which holds it.\n"
                f"- The script that showed this bug on staging before the fix was run "
                f"against it twice more and no longer shows it: {why}"
            )
            wanted = "closed"
        else:
            body = (
                f"Still shows on staging after the fix.\n\n"
                f"- Pull request #{number} is merged, and {name} runs `{version}`, which "
                "holds it.\n"
                f"- The script that showed this bug before the fix was run against it "
                f"twice more and still shows it: {why}\n\n"
                "The issue is open again. Nothing was rolled back."
            )
            wanted = "open"
        if github is None or not isinstance(issue, int):
            await note()
            said = "is fixed and verified" if outcome == "gone" else "still shows on staging"
            return Performed(
                outcome="ok",
                end=End(
                    "succeeded" if outcome == "gone" else "failed",
                    "verified" if outcome == "gone" else "still_shows",
                    f"The bug {said} ({name}, {version}): {why} The run is about no issue "
                    "on GitHub, so nothing was written there.",
                ),
            )
        try:
            await github.tell_issue(str(data["repository"]), issue, body, marker, state=wanted)
        except GitHubAppError as error:
            return Performed(
                end=End(
                    "waiting",
                    "issue_untold",
                    wait=(
                        "issue_untold",
                        f"Staging was asked about the fix of #{issue} ({why}), and that "
                        f"could not be written to the issue: {error} Decide to publish "
                        "again, which only writes it again; discarding leaves the issue "
                        "as it is.",
                    ),
                )
            )
        await note()
        if ctx.services.backlog is not None and item_id is not None:
            # The item follows what was just done to its issue, without waiting for
            # GitHub to be read again.
            await asyncio.to_thread(ctx.services.backlog.issue_left, item_id, wanted)
        if outcome == "gone":
            return Performed(
                outcome="ok",
                end=End(
                    "succeeded",
                    "verified",
                    f"Fixed and verified: #{issue} no longer shows on {name} ({version}), "
                    f"which holds pull request #{number}. The issue says so and is closed.",
                ),
            )
        held = await asyncio.to_thread(
            ctx.services.runs.hold_queue,
            ctx.item.run_id,
            f"The fix of #{issue} was merged and deployed, and the bug still shows on "
            f"staging ({version}). Look at its run, then resume the queue.",
        )
        return Performed(
            end=End(
                "failed",
                "still_shows",
                f"#{issue} still shows on {name} ({version}), which holds pull request "
                f"#{number}: {why} The issue is open again and says so."
                + (f" The queue “{held}” is held." if held else "")
                + " Nothing was rolled back.",
            )
        )


# --- auditing ---------------------------------------------------------------------------


class PlanAreas:
    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        prompt = ctx.prompt(
            {
                "repository": ctx.data["repository"],
                "base_sha": ctx.data["base_sha"],
                "max_areas": audit.MAX_AREAS,
            }
        )
        return _reader(ctx, lease, prompt, audit.PLAN_SCHEMA)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        answer, instead = _answer(ctx, commands, who="The planner")
        if answer is None:
            return instead or Failed("no_answer", "The planner gave no answer.")
        planned = audit.areas(answer)
        summary = _words(answer.get("summary"))
        output = {
            "summary": str(answer.get("summary") or "")[:20_000],
            "areas": planned,
            "left_out": [str(entry)[:300] for entry in (answer.get("left_out") or [])[:60]],
        }
        if not planned:
            # Nothing to split: the repository is audited as one scope after all.
            return Done("none", "one_area", f"No areas were named: {summary}", output=output)
        return Done(
            "areas",
            "planned",
            f"{len(planned)} area(s): {summary}",
            output=output,
            data={"areas": planned},
        )


def _browsing(ctx: Context, plan: Plan) -> Plan:
    """A step that looks at the project's application: it is told where it runs, may
    reach its hosts, and finds the test identity when one is stored."""
    application = ctx.data.get("application") or {}
    url = str(application.get("url") or "")
    if not url:
        return plan
    job = {
        **plan.job,
        "commands": [
            {**command, "env": {**command.get("env", {}), "APPLICATION_URL": url}}
            if command.get("name") == "agent"
            else command
            for command in plan.job.get("commands", [])
        ],
    }
    return dataclasses.replace(
        plan,
        job=job,
        application_hosts=tuple(
            str(host) for host in (application.get("hosts") or [application_host(url)]) if host
        ),
        identity_secret=str(application["secret"])
        if application.get("identity") and application.get("secret")
        else None,
    )


class Reproduce:
    """Whether the bug shows on the project's staging. An agent leaves a script that
    says so; the platform runs it twice more in the same sandbox, without the agent,
    and what those two runs say is what counts (``engine/reproduction.py``)."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        data = ctx.data
        issue = _about(data)
        prompt = ctx.prompt(
            {
                "application": data.get("application"),
                "repository": data["repository"],
                "subject": deliver.subject(data.get("issue") or issue, data["repository"]),
                "issue": issue,
                "staging": data.get("staging"),
            }
        )
        plan = _reader(ctx, lease, prompt, reproduction.SCHEMA)
        url = str((data.get("application") or {}).get("url") or "")
        again = {
            "argv": [
                "bash",
                "-c",
                f"test -f {reproduction.SCRIPT} || exit 97; exec node {reproduction.SCRIPT}",
            ],
            "cwd": reproduction.FOLDER,
            "env": {**deliver.TOOLS, "APPLICATION_URL": url},
            "timeout": reproduction.RUN_SECONDS,
            "echo": 20_000,
            "allow_failure": True,
        }
        job = {
            **plan.job,
            "commands": [
                # What an earlier try left is not this try's script.
                {
                    "name": "clear",
                    "argv": [
                        "bash",
                        "-euc",
                        f"rm -rf {reproduction.FOLDER} && mkdir -p {reproduction.FOLDER}",
                    ],
                    "timeout": 30,
                },
                *plan.job.get("commands", []),
                # The platform's own two runs of the script, after the agent is gone.
                {**again, "name": "again 1"},
                {**again, "name": "again 2"},
                {
                    "name": "script",
                    "argv": ["cat", reproduction.SCRIPT],
                    "timeout": 30,
                    "echo": reproduction.SCRIPT_CHARACTERS,
                    "allow_failure": True,
                },
            ],
        }
        seconds = plan.deadline_seconds + 2 * reproduction.RUN_SECONDS
        return _browsing(ctx, dataclasses.replace(plan, job=job, deadline_seconds=seconds))

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        answer, instead = _answer(ctx, commands, who="The agent that was to show the bug")
        if answer is None:
            return instead or Failed("no_answer", "The agent gave no answer.")
        by_name = {str(command.get("name")): command for command in commands}
        runs = [by_name[name] for name in ("again 1", "again 2") if name in by_name]
        said = str(answer.get("answer") or "")
        outcome, why, how = reproduction.judged(said, runs)
        kept = by_name.get("script") or {}
        script = str(kept.get("stdout") or "") if kept.get("exit_code") == 0 else ""
        summary = _words(answer.get("summary"), 700)
        missing = _words(answer.get("missing"), 500)
        found = {
            "outcome": outcome,
            # What the two runs said, or why they say nothing.
            "why": why,
            "runs": how,
            # What the agent said, which decides nothing by itself.
            "said": said,
            "summary": summary,
            "observed": _words(answer.get("observed"), 500),
            "tried": [_words(step, 300) for step in (answer.get("tried") or [])[:30]],
            "missing": missing,
            "staging": (ctx.data.get("staging") or {}).get("version"),
            # Kept for the last check, after the fix is deployed.
            "script": script[: reproduction.SCRIPT_CHARACTERS] if outcome == "shows" else "",
        }
        if outcome == "shows" and not ctx.dry and ctx.services.staging is not None:
            # Shown on staging, the bug is one to be dealt with: that confirms it.
            item_id = await asyncio.to_thread(ctx.services.runs.item_of, ctx.item.run_id)
            if item_id is not None:
                await asyncio.to_thread(
                    ctx.services.staging.confirm, str(ctx.data.get("project") or ""), item_id
                )
        detail = {
            "shows": f"The bug shows on staging. {why}",
            "does_not_show": f"The bug does not show on staging. {why}",
            "cannot_tell": f"{why}" + (f" What the report lacks: {missing}" if missing else ""),
        }[outcome]
        return Done(
            outcome,
            outcome,
            detail[:900],
            output={key: value for key, value in found.items() if key != "script"},
            data={"reproduction": found},
        )


class Recheck:
    """Whether the bug still shows on staging once the fix runs there. The script that
    showed it before the fix is run twice more, as it was kept; no agent takes part."""

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        kept = ctx.data.get("reproduction") or {}
        script = str(kept.get("script") or "")
        url = str((ctx.data.get("application") or {}).get("url") or "")
        if not script or kept.get("outcome") != "shows" or not url:
            # No script showed the bug on staging before the fix: there is nothing to
            # run again, and the step says so.
            return Plan(
                {"commands": [{"name": "nothing", "argv": ["true"], "timeout": 30}]},
                egress="none",
                cpu="1",
                memory="1Gi",
                deadline_seconds=300,
            )
        again = {
            "argv": ["node", reproduction.SCRIPT],
            "cwd": reproduction.FOLDER,
            "env": {**deliver.TOOLS, "APPLICATION_URL": url},
            "timeout": reproduction.RUN_SECONDS,
            "echo": 20_000,
            "allow_failure": True,
        }
        # The run's volume may be a new one by now: the script is put back where it was
        # kept from, as it was kept.
        place = {
            "name": "place",
            "argv": [
                "bash",
                "-euc",
                f"mkdir -p {reproduction.FOLDER} && cat > {reproduction.SCRIPT}",
            ],
            "stdin": script,
            "timeout": 30,
        }
        plan = Plan(
            {"commands": [place, {**again, "name": "again 1"}, {**again, "name": "again 2"}]},
            workspace=True,
            deadline_seconds=2 * reproduction.RUN_SECONDS + 300,
        )
        return _browsing(ctx, plan)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        by_name = {str(command.get("name")): command for command in commands}
        if "nothing" in by_name:
            return Done(
                "none",
                "not_checked",
                "No script showed this bug on staging before the fix, so there is nothing "
                "to run against it again. The bug stays fixed, not verified.",
                data={"staging_check": {"outcome": "none"}},
            )
        runs = [by_name[name] for name in ("again 1", "again 2") if name in by_name]
        outcome, why, how = reproduction.after(runs)
        version = str((ctx.data.get("deployment") or {}).get("version") or "")
        found = {"outcome": outcome, "why": why, "runs": how, "staging": version}
        detail = {
            "gone": f"The bug no longer shows on staging ({version}). {why}",
            "shows": f"The bug still shows on staging ({version}). {why}",
            "unsure": why,
        }[outcome]
        return Done(outcome, outcome, detail[:900], output=found, data={"staging_check": found})


class Audit:
    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        data = ctx.data
        area = ctx.each("areas")
        planned = data.get("areas") or []
        prompt = ctx.prompt(
            {
                "application": data.get("application"),
                "repository": data["repository"],
                "base_sha": data["base_sha"],
                "max_findings": audit.MAX_FINDINGS,
                "scope": data.get("scope") or {},
                "area": (planned[area], area, len(planned))
                if area is not None and area < len(planned)
                else None,
            }
        )
        plan = _reader(ctx, lease, prompt, audit.AUDIT_SCHEMA)
        return _browsing(ctx, plan) if ctx.task.application else plan

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        answer, instead = _answer(ctx, commands, who="The auditor")
        if answer is None:
            return instead or Failed("no_answer", "The auditor gave no answer.")
        area = ctx.each("areas")
        summary = _words(answer.get("summary"))
        blocked = answer.get("decision") == "BLOCKED"
        if blocked and area is None:
            return Failed("blocked", f"The auditor could not audit the scope: {summary}", answer)
        candidates = [] if blocked else audit.candidates(answer)
        audited: dict[str, Any] = {
            "area": area,
            "blocked": blocked,
            "summary": str(answer.get("summary") or "")[:20_000],
            "covered": [str(entry)[:300] for entry in (answer.get("covered") or [])[:60]],
            "not_covered": [str(entry)[:300] for entry in (answer.get("not_covered") or [])[:60]],
            "open_questions": [
                str(entry)[:1_000] for entry in (answer.get("open_questions") or [])[:30]
            ],
            "candidates": candidates,
        }
        if blocked:
            # One area that could not be audited does not end an audit of the whole.
            return Done(
                "nothing",
                "area_blocked",
                f"This area could not be audited: {summary}",
                output=audited,
            )
        if not candidates:
            return Done("nothing", "no_findings", summary, output=audited)
        return Done(
            "candidates",
            "candidates",
            f"{len(candidates)} candidate finding(s): {summary}",
            output=audited,
            data={"auditor": ctx.item.provider},
            given={"ordinal": 1},
        )


class Verify:
    """Independent reproductions, one after the other; no round is shown another."""

    def _rounds(self, ctx: Context) -> int:
        try:
            return max(1, min(int(ctx.params.get("rounds") or 2), 3))
        except (TypeError, ValueError):
            return 2

    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        data = ctx.data
        area = ctx.each("areas")
        found = await ctx.outputs(AUDITING)
        mine = [output for output in found if output.get("area") == area]
        prompt = ctx.prompt(
            {
                "application": data.get("application"),
                "repository": data["repository"],
                "base_sha": data["base_sha"],
                "findings": (mine[-1] if mine else {}).get("candidates") or [],
                "known": await _known(ctx),
                "ordinal": int(ctx.given.get("ordinal") or 1),
                "tests": [command.text for command in ctx.toolchain().tests],
            }
        )
        plan = _reader(ctx, lease, prompt, audit.VERIFY_SCHEMA)
        return _browsing(ctx, plan) if ctx.task.application else plan

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        answer, instead = _answer(ctx, commands, who="The verifier")
        if answer is None:
            return instead or Failed("no_answer", "The verifier gave no answer.")
        ordinal = int(ctx.given.get("ordinal") or 1)
        summary = _words(answer.get("summary"))
        detail = f"Round {ordinal}: {summary}"
        if ordinal < self._rounds(ctx):
            # The next reproduction, by the same subscription, told nothing of this one.
            again = {key: value for key, value in ctx.given.items() if key != "asked_again"}
            return Again(
                "verified",
                detail,
                {**again, "ordinal": ordinal + 1},
                output={"round": ordinal, "area": ctx.each("areas"), **answer},
            )
        return Done(
            "done",
            "verified",
            detail,
            output={"round": ordinal, "area": ctx.each("areas"), **answer},
        )


def _counted(counts: dict[str, int], words: dict[str, str]) -> str:
    return ", ".join(f"{counts[key]} {word}" for key, word in words.items() if counts[key])


async def _close_request(ctx: Context, facts: dict[str, Any]) -> None:
    """A run that an item asked for has done what the item asked."""
    services = ctx.services
    if ctx.dry or services.backlog is None:
        return
    item_id = await asyncio.to_thread(services.runs.item_of, ctx.item.run_id)
    if item_id is not None:
        await asyncio.to_thread(
            functools.partial(services.backlog.note_facts, item_id, facts, state="done")
        )


class ProposeFindings:
    """Decide from the rounds of verification, by the original's rule, and add what is
    confirmed to the backlog."""

    async def perform(self, ctx: Context) -> Performed:
        data = ctx.data
        services = ctx.services
        run_id = ctx.item.run_id
        audits = await ctx.outputs(AUDITING)
        if not audits:
            return Performed(end=End("failed", "unfinished", "The run ended without an audit."))
        plans = await ctx.outputs("agent.plan_areas")
        planned = data.get("areas") or []
        rounds = await ctx.outputs(VERIFYING)
        # How many independent reproductions decide a finding: what the flow says.
        wanted = max(1, min(ctx.setting(VERIFYING, "rounds", len(audit.ROUNDS)), 3))
        kind = str(ctx.params.get("kind") or "finding")
        if kind not in ITEM_KINDS:
            kind = "finding"
        # The latest audit of each area: a step given again to another account answers
        # once more for the same area.
        by_area: dict[int | None, dict[str, Any]] = {}
        for output in audits:
            by_area[output.get("area")] = output
        findings: list[dict[str, Any]] = []
        areas: list[dict[str, Any]] = []
        counts = {"CONFIRMED": 0, "REJECTED": 0, "FLAKY": 0, "BLOCKED": 0, "DUPLICATE": 0}
        number = 0
        for area, audited in sorted(by_area.items(), key=lambda entry: entry[0] or 0):
            by_round = {
                int(answer.get("round") or 0): answer
                for answer in rounds
                if answer.get("area") == area
            }
            answers = [by_round[ordinal] for ordinal in sorted(by_round)]
            name = planned[area]["name"] if area is not None and area < len(planned) else None
            confirmed = 0
            for local, finding in enumerate(audited.get("candidates") or [], start=1):
                number += 1
                tried = audit.attempts(answers, local)
                verdict = audit.disposition(tried, wanted)
                entry: dict[str, Any] = {
                    "number": number,
                    "title": finding["title"],
                    "severity": finding["severity"],
                    "lens": finding["lens"],
                    "area": name,
                    "disposition": verdict,
                    "notes": [
                        f"Round {index}: " + " ".join(str(t.get("note") or "").split())[:600]
                        for index, t in enumerate(tried, start=1)
                    ],
                    "duplicate_of": next(
                        (str(t["duplicate_of"])[:300] for t in tried if t.get("duplicate_of")),
                        None,
                    ),
                    "item_id": None,
                }
                if verdict == "CONFIRMED" and not ctx.dry and services.backlog is not None:
                    made = await asyncio.to_thread(
                        functools.partial(
                            services.backlog.produce,
                            data["project"],
                            title=finding["title"],
                            section=data.get("section"),
                            description=audit.description(finding, tried, data["base_sha"]),
                            facts={
                                "kind": kind,
                                "severity": finding["severity"],
                                "lens": finding["lens"],
                                "confidence": finding["confidence"],
                                "component": finding["affected_component"],
                                "files": finding["files"][:20],
                                "commit": data["base_sha"],
                            },
                            proposed_by="audit",
                            origin_ref=f"run:{run_id}:finding:{number}",
                            reason=f"Found and verified by the audit of {data['base_sha'][:12]}.",
                            run_id=run_id,
                        )
                    )
                    if made is None:
                        # The backlog already has it, from this run or under the same title.
                        verdict = entry["disposition"] = "DUPLICATE"
                    else:
                        entry["item_id"] = made["id"]
                if verdict == "CONFIRMED":
                    confirmed += 1
                counts[verdict] += 1
                findings.append(entry)
            if area is not None:
                areas.append(
                    {
                        "name": name,
                        "paths": (planned[area]["paths"] if area < len(planned) else [])[:12],
                        "summary": _words(audited.get("summary"), 600),
                        "blocked": bool(audited.get("blocked")),
                        "candidates": len(audited.get("candidates") or []),
                        "confirmed": confirmed,
                    }
                )

        def gathered(key: str, limit: int) -> list[str]:
            seen: list[str] = []
            for output in by_area.values():
                for value in output.get(key) or []:
                    if value not in seen:
                        seen.append(value)
            return seen[:limit]

        reached = {entry["name"] for entry in areas}
        missed = [str(e.get("name")) for e in planned if str(e.get("name")) not in reached]
        plan = plans[-1] if plans else {}
        result = {
            "summary": plan.get("summary") if planned else next(iter(by_area.values()))["summary"],
            "covered": gathered("covered", 80),
            "not_covered": (
                gathered("not_covered", 60)
                + [str(entry) for entry in plan.get("left_out") or []]
                + [f"The area {name}: not reached" for name in missed]
            )[:100],
            "open_questions": gathered("open_questions", 40),
            "findings": findings,
            "counts": counts,
            "areas": areas,
        }
        said = _counted(
            counts,
            {
                "CONFIRMED": "confirmed",
                "REJECTED": "not reproduced",
                "FLAKY": "reproduced once only",
                "BLOCKED": "could not be verified",
                "DUPLICATE": "already known",
            },
        )
        await _close_request(ctx, {"audit_run": str(run_id), "confirmed": counts["CONFIRMED"]})
        over = f" in {len(areas)} area(s)" if areas else ""
        if not number:
            end = End(
                "succeeded",
                "no_findings",
                f"The audit found nothing{over}.",
                data={"result": result},
            )
        else:
            end = End(
                "succeeded",
                "findings" if counts["CONFIRMED"] else "nothing_confirmed",
                f"{number} candidate finding(s){over}: {said}.",
                data={"result": result},
            )
        return Performed(outcome="ok", end=end)


# --- looking for enhancements -----------------------------------------------------------


class Discover:
    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        data = ctx.data
        prompt = ctx.prompt(
            {
                "repository": data["repository"],
                "base_sha": data["base_sha"],
                "max_proposals": discover.MAX_PROPOSALS,
                "scope": data.get("scope") or {},
                "known": await _known(ctx),
            }
        )
        return _reader(ctx, lease, prompt, discover.DISCOVER_SCHEMA)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        answer, instead = _answer(ctx, commands, who="The discoverer")
        if answer is None:
            return instead or Failed("no_answer", "The discoverer gave no answer.")
        proposals = discover.proposals(answer)
        summary = _words(answer.get("summary"))
        output = {"summary": str(answer.get("summary") or "")[:20_000], "proposals": proposals}
        if not proposals:
            return Done("nothing", "nothing_proposed", summary, output=output)
        return Done(
            "proposals",
            "proposed",
            f"{len(proposals)} proposal(s): {summary}",
            output=output,
            data={"discoverer": ctx.item.provider},
        )


class ReviewProposals:
    async def plan(self, ctx: Context, lease: Lease | None) -> Plan:
        data = ctx.data
        found = await ctx.outputs("agent.discover")
        prompt = ctx.prompt(
            {
                "repository": data["repository"],
                "base_sha": data["base_sha"],
                "proposals": (found[-1] if found else {}).get("proposals") or [],
                "known": await _known(ctx),
            }
        )
        return _reader(ctx, lease, prompt, discover.REVIEW_SCHEMA)

    async def conclude(self, ctx: Context, commands: list[dict[str, Any]], log: str) -> Concluded:
        answer, instead = _answer(ctx, commands, who="The reviewer")
        if answer is None:
            return instead or Failed("no_answer", "The reviewer gave no answer.")
        return Done("done", "reviewed", _words(answer.get("summary")), output=answer)


class ProposeEnhancements:
    async def perform(self, ctx: Context) -> Performed:
        data = ctx.data
        services = ctx.services
        run_id = ctx.item.run_id
        found = await ctx.outputs("agent.discover")
        if not found:
            return Performed(end=End("failed", "unfinished", "The run ended without a search."))
        proposals = found[-1].get("proposals") or []
        reviews = await ctx.outputs("agent.review_proposals")
        review = reviews[-1] if reviews else {}
        listed: list[dict[str, Any]] = []
        counts = {
            "APPROVE": 0,
            "REQUEST_CHANGES": 0,
            "BLOCKED": 0,
            "DUPLICATE": 0,
            "NOT_REVIEWED": 0,
        }
        for number, proposal in enumerate(proposals, start=1):
            judged = discover.review_of(review, number)
            verdict = discover.verdict(judged)
            entry: dict[str, Any] = {
                "number": number,
                "title": proposal["title"],
                "risk": proposal["risk"],
                "persona": proposal["persona"],
                "disposition": verdict,
                "notes": [" ".join(str((judged or {}).get("summary") or "").split())[:600]],
                "duplicate_of": str((judged or {}).get("duplicate_of") or "")[:300] or None,
                "item_id": None,
            }
            writes = not ctx.dry and services.backlog is not None
            if verdict == "APPROVE" and judged is not None and writes and services.backlog:
                made = await asyncio.to_thread(
                    functools.partial(
                        services.backlog.produce,
                        data["project"],
                        title=proposal["title"],
                        section=data.get("section"),
                        description=discover.description(proposal, judged, data["base_sha"]),
                        facts={
                            "kind": "enhancement",
                            "risk": proposal["risk"],
                            "persona": proposal["persona"],
                            "commit": data["base_sha"],
                        },
                        proposed_by="discovery",
                        origin_ref=f"run:{run_id}:enhancement:{number}",
                        reason="Proposed by a search for enhancements and approved in review.",
                        run_id=run_id,
                    )
                )
                if made is None:
                    verdict = entry["disposition"] = "DUPLICATE"
                else:
                    entry["item_id"] = made["id"]
            counts[verdict] += 1
            listed.append(entry)
        result = {"summary": found[-1].get("summary"), "proposals": listed, "counts": counts}
        if not proposals:
            end = End(
                "succeeded",
                "nothing_proposed",
                "The search proposed nothing.",
                data={"result": result},
            )
        else:
            said = _counted(
                counts,
                {
                    "APPROVE": "wait for your approval",
                    "REQUEST_CHANGES": "would need changes",
                    "BLOCKED": "stopped in review",
                    "DUPLICATE": "already known",
                    "NOT_REVIEWED": "not reviewed",
                },
            )
            end = End(
                "succeeded",
                "proposed" if counts["APPROVE"] else "nothing_approved",
                f"{len(proposals)} proposal(s): {said}.",
                data={"result": result},
            )
        return Performed(outcome="ok", end=end)


SANDBOX: Final[dict[str, SandboxTask]] = {
    "workspace.clone": Clone(),
    "workspace.install": Install(),
    "workspace.update": Update(),
    "workspace.provide": Provide(),
    "check.tests": RunTests(),
    "check.secrets": ScanSecrets(),
    "workspace.checkout": Checkout(),
    "agent.implement": Implement(),
    "agent.review": Review(),
    "agent.change": Change(),
    "agent.check": Check(),
    "agent.report": Report(),
    "check.change": CheckChange(),
    "change.collect": CollectChange(),
    "agent.plan_areas": PlanAreas(),
    "agent.audit": Audit(),
    "agent.verify": Verify(),
    # The same two, looking at the running application: the catalogue says so, and the
    # prompt and what the step may reach follow from that.
    "agent.audit_application": Audit(),
    "agent.verify_application": Verify(),
    "staging.reproduce": Reproduce(),
    "staging.recheck": Recheck(),
    "fix.plan": PlanFix(),
    "fix.plan_check": CheckFixPlan(),
    "fix.review": ReviewFix(),
    "agent.discover": Discover(),
    "agent.review_proposals": ReviewProposals(),
}
PLATFORM: Final[dict[str, PlatformTask]] = {
    "people.approval": Approval(),
    "github.pull_request": PullRequest(),
    "github.checks": Checks(),
    "github.rerun": Rerun(),
    "github.failed_check": FailedCheck(),
    "github.push": Push(),
    "github.conflicts": Conflicts(),
    "github.update": PushUpdate(),
    "github.merge": Merge(),
    "deploy.argocd": Deployed(),
    "staging.result": StagingResult(),
    "findings.propose": ProposeFindings(),
    "proposals.propose": ProposeEnhancements(),
}
assert set(SANDBOX) | set(PLATFORM) == {  # noqa: S101 - the catalogue and the code agree
    # The tasks that ask a model over an API are in ``asking``, the ones the run's
    # workbench carries out in ``bench_tasks``.
    key
    for key, task in TASKS.items()
    if task.where not in ("control", "model", "bench", "part", "review")
}
