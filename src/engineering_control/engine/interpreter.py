"""The interpreter: one engine that runs every flow.

The launcher knows pods and asks a flow three things about a run: what the next step's
sandbox is to do, what a finished step's result means, and how the run ends. This engine
answers them for any flow document. It finds the task the step stands for, lets the task
say what happened, and follows the document to what comes next.

What holds for every flow is kept here and not in the tasks or the documents:

- A task that judges another's work is given to the other subscription than the one
  that did the work. A task that is gone back to stays with the subscription it had.
- Going back to a task is a round. A run has as many rounds as its flow says, never more
  than the platform's ceiling; the round that would be one too many ends the run.
- A run has a budget of time and, when its flow says so, of tokens; once it is used up
  no further task is started.
- The platform's own tasks (the administrator's decision, publishing, adding to the
  backlog) come after the sandboxes' tasks and are carried out by the platform, with
  credentials no sandbox ever holds.
- A run of the evaluation lab goes through the same tasks and leaves nothing behind: it
  ends where the administrator's decision would be, and adds nothing to the backlog.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
from typing import Any, Final

import structlog

from engineering_control.agent_models import flow_model
from engineering_control.dashboard.backlog_items import BacklogItems
from engineering_control.dashboard.staging import Staging
from engineering_control.engine import (
    amend,
    catalogue,
    conditions,
    parts,
    provide,
    routing,
    stages,
)
from engineering_control.engine.agents import Agents
from engineering_control.engine.asking import MODEL
from engineering_control.engine.bench_tasks import BENCH, RUNS_THE_PROJECT
from engineering_control.engine.builtin import BUILTIN, FLOW_OF_KIND
from engineering_control.engine.catalogue import PAID_BY_KEY, TASKS
from engineering_control.engine.document import Document, FlowInvalid, Node, parse
from engineering_control.engine.summaries import Summaries
from engineering_control.engine.tasks import (
    PLATFORM,
    SANDBOX,
    UNASKED,
    Again,
    Approval,
    Context,
    Done,
    Failed,
    Services,
    merges_after,
    publishes_unasked,
    without_asking_of,
)
from engineering_control.github_app import GitHubApp
from engineering_control.models.service import ONE, Question, Reply
from engineering_control.sandbox.flows import (
    Checkouts,
    End,
    Follow,
    Plan,
    Result,
    account_trouble,
)
from engineering_control.sandbox.runs import Lease, Runs, StepWork
from engineering_control.sandbox.steps import Verdict

LOG = structlog.get_logger(__name__)
MAX_HOPS: Final = routing.MAX_HOPS
# The tasks after which a project is installed: what it keeps for its runs is added then.
INSTALLS: Final = ("workspace.install", "workspace.checkout")
# Every task that is a step in a sandbox: one of its own, or the one the run keeps.
STEPS: Final = {**SANDBOX, **BENCH}
Documents = Callable[[str, int], Document | None]


def _named(steps: list[Node]) -> tuple[set[str], set[str]]:
    """What steps that add to the sandbox name: the entries of the platform's list, and
    the names a project keeps commands of somebody's writing under (the ones a step says
    it runs, and the one its own commands and settings would be kept under)."""
    keys: set[str] = set()
    own: set[str] = set()
    for step in steps:
        try:
            keys.update(provide.keys_of(step.params.get("add")))
        except provide.Unknown:
            pass
        own.update(provide.OWN.findall(str(step.params.get("kept") or "")))
        raw = step.params.get("commands")
        lines = [str(line) for line in raw] if isinstance(raw, list) else []
        settings = str(step.params.get("environment") or "")
        if lines or settings.strip():
            own.add(provide.own_key(lines, settings))
    return keys, own


def _own_before(document: Document, data: dict[str, Any], had: set[str]) -> list[dict[str, Any]]:
    """The commands and settings of somebody's writing the run was given before its
    sandbox began anew, as the steps that added them say them. ``had``: what is there
    already, or is added anyway."""
    found: list[dict[str, Any]] = []
    for entry in provide.before(data):
        step = document.node(str(entry.get("at") or "")) if entry.get("own") else None
        if step is None or step.task != provide.TASK:
            continue
        if entry.get("of") and set(entry["of"]) <= had:
            # They are the project's own, and those are given as the project has them now.
            continue
        raw = step.params.get("commands")
        lines = [str(line) for line in raw] if isinstance(raw, list) else []
        settings = " ".join(str(step.params.get("environment") or "").split())
        key = provide.own_key(lines, settings)
        if key in had or any(key == other["key"] for other in found):
            continue
        found += provide.own_of(
            [
                {
                    "key": key,
                    "title": entry.get("title"),
                    "commands": lines,
                    "environment": settings,
                }
            ]
        )
    return found


def _failed(outcome: str, detail: str, output: dict[str, Any] | None = None) -> Result:
    return Result(Verdict(False, outcome, detail), output=output)


class Engine:
    def __init__(
        self,
        runs: Runs,
        github: GitHubApp | None,
        backlog: BacklogItems | None,
        documents: Documents | None = None,
        agents: Agents | None = None,
        summaries: Summaries | None = None,
        staging: Staging | None = None,
        ranker: Any = None,
        without_asking: Any = None,
    ) -> None:
        # The agents the administrator defined, for the tasks that name one.
        self.agents = agents
        self.runs = runs
        self.services = Services(
            runs, github, backlog, Checkouts(github), summaries, staging, ranker, without_asking
        )
        # Where a version of a flow other than the platform's own is read from.
        self.documents = documents

    # --- which flow, which task ----------------------------------------------------------

    def document(self, item: StepWork) -> Document:
        """The flow the run follows: the version it started with."""
        flow = item.run_data.get("flow") or {}
        carried = item.run_data.get("flow_document")
        if carried:
            # A run of the evaluation lab carries the flow it tries.
            try:
                return parse(carried)
            except FlowInvalid as error:
                raise ValueError(f"the flow the run carries cannot be read: {error}") from error
        key = str(flow.get("key") or FLOW_OF_KIND.get(item.run_kind) or "")
        version = int(flow.get("version") or 0)
        found = self.documents(key, version) if version and self.documents is not None else None
        if found is None:
            found = BUILTIN.get(key)
        if found is None:
            raise ValueError(f"the run follows the flow {key}, which is not there")
        # The parts the flow runs, at the versions the run started with, in place of the
        # tasks that run them.
        pinned = flow.get("parts") if isinstance(flow.get("parts"), dict) else None
        expanded, wrong, _origin = parts.expand(found, pinned=pinned)
        if wrong:
            raise ValueError(str(wrong[0]["text"]))
        return expanded

    def _context(self, item: StepWork, node: Node | None = None) -> Context:
        document = self.document(item)
        found = node or document.node(item.name)
        if found is None or found.task not in TASKS:
            raise ValueError(f"the flow {document.key} has no task {item.name}")
        return Context(
            item=item,
            document=document,
            node=found,
            task=TASKS[found.task],
            services=self.services,
            dry=bool(item.run_data.get("evaluation")),
        )

    # --- the launcher's three questions --------------------------------------------------

    async def _agent(self, ctx: Context) -> None:
        """Give the step its agent, when its task names one, and the notes that wait for
        it."""
        notes_for = getattr(self.runs, "notes_for", None)
        if notes_for is not None and not ctx.dry:
            ctx.notes = await asyncio.to_thread(notes_for, ctx.item.step_id)
        named = str(ctx.node.params.get("agent") or "")
        if not named:
            return
        found = await asyncio.to_thread(self.agents.get, named) if self.agents else None
        if found is None:
            raise ValueError(
                f"{ctx.node.id} names an agent that is not there any more: choose another "
                "in the flow, or none"
            )
        ctx.agent = found

    async def _told(self, ctx: Context, noted: dict[str, Any]) -> None:
        """Keep with the step what it was told with: the wording, the model, and the notes
        that were added for it, which are used from now on."""
        if ctx.notes_told:
            noted["notes"] = list(ctx.notes_told)
            await asyncio.to_thread(self.runs.notes_told, ctx.item.step_id, ctx.notes_told)
        if noted:
            await asyncio.to_thread(self.runs.note_step, ctx.item.step_id, noted)

    async def _agents(self, document: Document) -> dict[str, dict[str, Any]]:
        """The agents the flow's tasks name, for choosing who a task is given to."""
        named = [str(node.params.get("agent") or "") for node in document.nodes]
        if self.agents is None or not any(named):
            return {}
        return await asyncio.to_thread(self.agents.of, named)

    async def plan(self, item: StepWork, lease: Lease | None) -> Plan:
        ctx = self._context(item)
        await self._agent(ctx)
        plan = await STEPS[ctx.node.task].plan(ctx, lease)
        noted: dict[str, Any] = {}
        if ctx.prompt_used is not None:
            # Which wording the agent was given: traceable to a version of the flow.
            noted["prompt"] = ctx.prompt_used
        if ctx.model_used is not None:
            noted["model"] = ctx.model_used
        await self._told(ctx, noted)
        # What the run was given beyond the image is there for every step of it.
        return replace(plan, job=provide.equip(plan.job, item.run_data))

    async def conclude(
        self, item: StepWork, commands: list[dict[str, Any]] | None, log: str
    ) -> Result:
        if not commands:
            return _failed("no_result", "The sandbox ended without a result.")
        try:
            ctx = self._context(item)
        except ValueError as error:
            return _failed("unknown", str(error))
        if ctx.task.account:
            trouble = account_trouble(
                item,
                commands,
                retry_provider=self._provider(
                    ctx.node,
                    item.run_data.get("ran") or {},
                    again=int(item.input.get("round") or 1) > 1,
                ),
            )
            if trouble is not None:
                return trouble
        concluded = await STEPS[ctx.node.task].conclude(ctx, commands, log)
        if not ctx.dry:
            lacking, known = self._lacking(ctx, concluded, commands)
            if lacking:
                again = await self._provide(ctx, concluded, lacking)
                if again is not None:
                    return again
            elif known and isinstance(concluded, Failed):
                # It was added already, and the step says the same: nothing more to add.
                concluded = replace(
                    concluded,
                    detail=f"{concluded.detail} {provide.titles(known)} had been added to "
                    "this run's sandbox before this step.",
                )
        if isinstance(concluded, Failed) and (back := self._sent_back(ctx, concluded)):
            concluded = back
        if isinstance(concluded, Done):
            # How the task ended, in the flow's own words: what a simulation of a changed
            # flow goes by when it is asked how this run would have gone on.
            await asyncio.to_thread(self.runs.note_step, item.step_id, {"went": concluded.outcome})
            if not ctx.dry and ctx.node.task == provide.TASK and ctx.node.params.get("keep"):
                concluded = await self._kept(ctx, concluded)
        if isinstance(concluded, Failed):
            return _failed(concluded.label, concluded.detail, concluded.output)
        if isinstance(concluded, Again):
            return Result(
                Verdict(True, concluded.label, concluded.detail),
                output=concluded.output,
                follow=(Follow(item.name, item.provider, concluded.given),),
            )
        result = await self._route(ctx, concluded)
        return result if ctx.dry else await self._given_first(ctx, concluded, result)

    # --- what a run is given before a step has to find the lack --------------------------

    async def _kept(self, ctx: Context, done: Done) -> Done:
        """The project keeps what this step added, the names of the platform's list and
        the commands written for it alike: its next runs are given it before a step has
        to find the lack again."""
        keeps = getattr(self.runs, "project_keeps", None)
        params = ctx.node.params
        keys = [
            str(entry.get("key"))
            for entry in (done.output or {}).get("added") or []
            if isinstance(entry, dict) and str(entry.get("key")) in provide.CATALOGUE
        ]
        raw = params.get("commands")
        lines = [str(line) for line in raw] if isinstance(raw, list) else []
        settings = str(params.get("environment") or "").strip()
        own: dict[str, Any] | None = None
        if (lines or settings) and not params.get("kept"):
            # Where it stands before the installation, the next runs need it there too.
            ahead = [
                ctx.document.node(name)
                for name in (ctx.node.next or {}).values()
                if isinstance(name, str)
            ]
            own = {
                "title": str(params.get("title") or ""),
                "commands": lines,
                "environment": settings,
                "first": any(n is not None and n.task == "workspace.install" for n in ahead),
            }
        if keeps is None or not (keys or own):
            return done
        try:
            new = await asyncio.to_thread(
                lambda: keeps(
                    ctx.item.run_id,
                    keys,
                    why=f"A run showed that its sandbox lacks it (added by {ctx.node.id}).",
                    **({"own": own} if own else {}),
                )
            )
        except Exception as error:  # noqa: BLE001 - the run goes on all the same
            LOG.warning("not_kept_for_project", run=str(ctx.item.run_id), error=repr(error)[:200])
            return done
        if not new:
            return done
        titles = [
            {"title": provide.CATALOGUE[key].title} for key in new if key in provide.CATALOGUE
        ]
        if own and any(key not in provide.CATALOGUE for key in new):
            titles.append({"title": own["title"] or "the commands written for this run"})
        return replace(
            done,
            detail=f"{done.detail} The project keeps {provide.titles(titles)} for its next "
            "runs: they are given it before a step has to find it missing.",
        )

    async def _given_first(self, ctx: Context, done: Done, result: Result) -> Result:
        """Before the step that follows, add to the run's sandbox what is known to be
        wanted. Before the project is installed: the toolchains its own commands start
        and the image does not hold, and what the project keeps that installing needs.
        Once it is installed: the rest of what the project keeps. And what an agent that
        did its task says it left tests out for. By a fixed rule, no model asked: a task
        that adds it is put before the step that follows, for this run alone. Where that
        cannot be done the run goes on as it would have."""
        item, document, node = ctx.item, ctx.document, ctx.node
        change = getattr(self.runs, "amend", None)
        if change is None or not result.verdict.succeeded or len(result.follow) != 1:
            return result
        if result.wait is not None or node.task == provide.TASK:
            return result
        follow = result.follow[0]
        first = document.node(follow.name)
        # Steps that add to the sandbox may stand there already, put in for this run by
        # the supervisor or by this rule: what they name is theirs to add, and what the
        # project keeps beyond that is given before them all the same.
        ahead: list[Node] = []
        following = first
        while following is not None and following.task == provide.TASK:
            if following in ahead:
                return result
            ahead.append(following)
            way = stages.expected(following.task)
            following = document.node(str(following.next.get(str(way)) or "")) if way else None
        if (
            first is None
            or following is None
            or following.task not in TASKS
            or TASKS[following.task].loops
        ):
            return result
        named, own_named = _named(ahead)
        data = {**item.run_data, **(result.data or {})}
        keep = False
        sign = ""
        written: list[dict[str, Any]] = []
        commands = data.get("toolchain") or {}
        had = provide.own_given(data)
        # An agent that resolves what conflicts starts them as well, on a new volume.
        lost = node.task == "workspace.update" and bool((result.data or {}).get("provided_before"))
        installs = following.task == "workspace.install" and not following.params.get("commands")
        if installs or lost:
            # Installing starts the toolchain already: it is there before, not after.
            needs = [
                lack for lack in provide.needed(commands) if not provide.has(data, lack["key"])
            ]
            kept = provide.first_of(
                provide.additions_of([*(commands.get("additions") or []), *provide.before(data)])
            )
            keys = [lack["key"] for lack in needs]
            keys += [key for key in kept if key not in keys and not provide.has(data, key)]
            written = [
                entry
                for entry in provide.own_of(commands.get("own_additions"))
                if entry["first"] and entry["key"] not in had
            ]
            if needs:
                sign = needs[0]["sign"]
                why = (
                    f"A fixed rule, no model asked: the project's own commands start {sign}, "
                    "which the sandbox image does not hold."
                )
                says = f"the project's own commands start {sign}, which the image does not hold"
                keep = True
            else:
                why = "A fixed rule, no model asked: the project keeps this for its runs."
                says = "the project keeps it for its runs"
        elif node.task in INSTALLS and node.params.get("install", True):
            kept = provide.additions_of(commands.get("additions"))
            keys = [key for key in kept if not provide.has(data, key)]
            written = [
                entry
                for entry in provide.own_of(commands.get("own_additions"))
                if entry["key"] not in had
            ]
            why = "A fixed rule, no model asked: the project keeps this for its runs."
            says = "the project keeps it for its runs"
            # What this run alone was given, on the volume it no longer has.
            again = [
                key
                for key in provide.additions_of(provide.before(data))
                if key not in keys and not provide.has(data, key)
            ]
            own_again = _own_before(document, data, had | {entry["key"] for entry in written})
            if again or own_again:
                keys = [*keys, *again][: provide.AT_MOST]
                written = [*written, *own_again]
                why = (
                    "A fixed rule, no model asked: the run had this before its sandbox began anew."
                )
                says = "the run had it before its sandbox began anew"
        elif ctx.task.account:
            found = [
                lack
                for lack in provide.passed_over(done.output)
                if not provide.has(data, lack["key"])
            ]
            keys = [lack["key"] for lack in found]
            sign = found[0]["sign"] if found else ""
            why = (
                f"A fixed rule, no model asked: {node.id} left tests out because its "
                f"sandbox lacks it (“{sign}”)."
            )
            says = f"{node.id} left tests out for want of it"
            keep = True
        else:
            return result
        keys = [key for key in keys if key not in named]
        written = [entry for entry in written if entry["key"] not in own_named]
        given = [e for e in data.get("provided") or [] if isinstance(e, dict)]
        own = provide.own_settings(written)
        if not (keys or own) or len(given) + len(keys) + bool(own) > provide.AT_MOST:
            return result
        number = 1
        while document.node(f"provide-{number}") is not None:
            number += 1
        new_id = f"provide-{number}"
        names = provide.titles(
            [
                *({"title": provide.CATALOGUE[key].title} for key in keys),
                *([{"title": own["title"]}] if own else []),
            ]
        )
        try:
            await asyncio.to_thread(
                lambda: change(
                    item.run_id,
                    kind=amend.BEFORE,
                    step=first.id,
                    value={
                        "id": new_id,
                        "task": provide.TASK,
                        "with": {
                            **({"add": ", ".join(keys)} if keys else {}),
                            **own,
                            **({"keep": True} if keep else {}),
                        },
                    },
                    by="supervisor",
                    why=why,
                    ended=node.id,
                )
            )
        except Exception as refused:  # noqa: BLE001 - the run goes on as it would have
            LOG.warning("not_given_first", run=str(item.run_id), step=node.id, why=str(refused))
            return result
        LOG.info("given_first", run=str(item.run_id), step=node.id, added=names)
        verdict = result.verdict
        return replace(
            result,
            verdict=Verdict(
                True,
                verdict.outcome,
                f"{verdict.detail or ''} Before {first.id}, {names} is added to this "
                f"run's sandbox: {says}.".strip(),
            ),
            # The step that would have followed is taken after it, with what it was given.
            follow=(Follow(new_id, None, dict(follow.given or {})),),
        )

    # --- what a step lacks ---------------------------------------------------------------

    async def ended_by_cluster(self, item: StepWork, said: str) -> Result | None:
        """A step the cluster ended before it gave a result, with what the cluster says
        of it. Where that shows something the platform adds by itself (more room for
        temporary files, when the step's /tmp was full; a word to the agent, when it used
        more memory than it may), it is added and the step is
        taken again. None otherwise: the step then fails with what the cluster says."""
        try:
            ctx = self._context(item)
        except ValueError:
            return None
        if ctx.dry or ctx.node.task == provide.TASK:
            return None
        found = [
            lack
            for lack in provide.lacks(shown=said)
            if ctx.task.account or not provide.CATALOGUE[lack["key"]].agents_only
        ]
        lacking = [lack for lack in found if not provide.has(item.run_data, lack["key"])]
        if lacking:
            return await self._provide(ctx, Failed("failed", said), lacking)
        if found:
            # It was added already, and the cluster says the same: nothing more to add.
            return _failed(
                "failed",
                f"{said.strip()} {provide.titles(found)} had been added to this run's "
                "sandbox before this step.",
            )
        return None

    @staticmethod
    def _lacking(
        ctx: Context, concluded: Any, commands: list[dict[str, Any]]
    ) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
        """What the step shows that its sandbox lacks and the platform can add: what the
        run was not given yet, and what it was given already. An agent that could not
        do its task says so in its own words; commands that failed show it in theirs."""
        if ctx.node.task == provide.TASK:
            return [], []
        said = shown = ""
        if isinstance(concluded, Failed) and ctx.task.account:
            output = concluded.output or {}
            said = " ".join(
                str(part) for part in (concluded.detail, output.get("blocked_reason")) if part
            )
        elif isinstance(concluded, Failed) or ctx.node.task == "check.tests":
            shown = "\n".join(
                f"{command.get('stdout') or ''}\n{command.get('stderr') or ''}"[-40_000:]
                for command in commands
                if command.get("exit_code") not in (0, None)
            )
        if not said and not shown:
            return [], []
        found = provide.lacks(said=said, shown=shown)
        given = [lack for lack in found if provide.has(ctx.item.run_data, lack["key"])]
        return [lack for lack in found if lack not in given], given

    async def _provide(
        self, ctx: Context, concluded: Any, lacking: list[dict[str, str]]
    ) -> Result | None:
        """Add what the step lacks to the run's sandbox, and take the step again: a task
        that adds it is put before the step, for this run alone, and the run goes there.
        None where that cannot be done: the step then ends as it would have."""
        item, document, node = ctx.item, ctx.document, ctx.node
        given = [e for e in item.run_data.get("provided") or [] if isinstance(e, dict)]
        change = getattr(self.runs, "amend", None)
        if change is None or len(given) + len(lacking) > provide.AT_MOST:
            return None
        number = 1
        while document.node(f"provide-{number}") is not None:
            number += 1
        new_id = f"provide-{number}"
        names = provide.titles(lacking)
        sign = lacking[0]["sign"]
        try:
            await asyncio.to_thread(
                lambda: change(
                    item.run_id,
                    kind=amend.BEFORE,
                    step=node.id,
                    value={
                        "id": new_id,
                        "task": provide.TASK,
                        # The project keeps it: its next runs do not find the lack again.
                        "with": {
                            "add": ", ".join(lack["key"] for lack in lacking),
                            "keep": provide.stays([lack["key"] for lack in lacking]),
                        },
                    },
                    by="supervisor",
                    why=f"A fixed rule, no model asked: {node.id} showed that its sandbox "
                    f"lacks {names} (“{sign}”).",
                    ended=node.id,
                )
            )
        except Exception as refused:  # noqa: BLE001 - the step then ends as it would have
            LOG.warning("not_provided", run=str(item.run_id), step=node.id, why=str(refused))
            return None
        base = concluded.detail if isinstance(concluded, (Failed, Done)) else None
        one = len(lacking) == 1
        detail = (
            f"{base or 'The step could not do its work.'} Its sandbox lacks {names}: "
            f"{'it is' if one else 'they are'} added for this run, and {node.id} is taken again."
        )
        lacked = [
            *(item.run_data.get("lacked") or []),
            {"step": node.id, "keys": [lack["key"] for lack in lacking], "sign": sign},
        ]
        LOG.info("provided", run=str(item.run_id), step=node.id, added=names)
        return Result(
            Verdict(True, "lacks", detail),
            output=concluded.output,
            data={"lacked": lacked},
            follow=(
                Follow(
                    new_id,
                    None,
                    {key: value for key, value in (item.input or {}).items() if key != "went"},
                ),
            ),
        )

    # --- a step that asks a model --------------------------------------------------------

    async def chosen_model(self, item: StepWork, provider: str) -> str:
        """The model the step will be started with on that provider, before it has an
        account: what its task or its agent names, else what the platform names for a
        flow's agents, else "" for the client's own (17 December: reviews that would run
        on the platform's model waited for the client's own, which the subscription
        refused until a time it said)."""
        ctx = self._context(item)
        named = str(ctx.node.params.get("agent") or "")
        if named and self.agents is not None:
            ctx.agent = await asyncio.to_thread(self.agents.get, named)
        chosen = ctx.model(provider).get("model") or flow_model(provider)
        return str(chosen or "")

    def where(self, item: StepWork) -> str:
        """Where the step is carried out: in a sandbox of its own ("sandbox"), in the
        sandbox the run keeps ("bench"), or by a model asked over an API ("model").

        29 December: a bug's test asked the PostgreSQL its run was given, and was run in
        the workbench, which has none: it failed before the fix and after it alike, and a
        fix that was right was given up after three rounds."""
        try:
            node = self.document(item).node(item.name)
        except ValueError:
            return "sandbox"
        if node is None or node.task not in TASKS:
            return "sandbox"
        if node.task in RUNS_THE_PROJECT and provide.services(item.run_data):
            return "sandbox"
        return "model" if node.task in MODEL else "bench" if node.task in BENCH else "sandbox"

    async def question(self, item: StepWork) -> Question:
        ctx = self._context(item)
        await self._agent(ctx)
        asked = await MODEL[ctx.node.task].question(ctx)
        noted: dict[str, Any] = {}
        if ctx.model_used is not None:
            noted["model"] = ctx.model_used
        if ctx.prompt_used is not None:
            noted["prompt"] = ctx.prompt_used
        await self._told(ctx, noted)
        return asked

    async def questions(self, item: StepWork) -> list[tuple[str, Question]]:
        """The questions the step asks, each by a name: one for most tasks, several for
        a task that asks about several things at once, in one batch."""
        ctx = self._context(item)
        await self._agent(ctx)
        task = MODEL[ctx.node.task]
        several = getattr(task, "questions", None)
        asked: list[tuple[str, Question]] = (
            await several(ctx) if several is not None else [(ONE, await task.question(ctx))]
        )
        noted: dict[str, Any] = {}
        if ctx.model_used is not None:
            noted["model"] = ctx.model_used
        if ctx.prompt_used is not None:
            noted["prompt"] = ctx.prompt_used
        await self._told(ctx, noted)
        return asked

    async def unasked(self, item: StepWork, done: Done) -> Result:
        """Go on from a task that ended without asking its model."""
        try:
            ctx = self._context(item)
        except ValueError as error:
            return _failed("unknown", str(error))
        await asyncio.to_thread(self.runs.note_step, item.step_id, {"went": done.outcome})
        return await self._route(ctx, done)

    async def answered_all(
        self, item: StepWork, replies: dict[str, Reply], failed: dict[str, str]
    ) -> Result:
        """Go on from what several questions of one step brought: the answers by the
        questions' names, and why the others brought none."""
        try:
            ctx = self._context(item)
        except ValueError as error:
            return _failed("unknown", str(error))
        task = MODEL[ctx.node.task]
        several = getattr(task, "answered_all", None)
        if several is None:
            return _failed("unknown", f"{ctx.node.id} asks one question at a time")
        concluded = await several(ctx, replies, failed)
        if isinstance(concluded, Done):
            await asyncio.to_thread(self.runs.note_step, item.step_id, {"went": concluded.outcome})
        if isinstance(concluded, Failed | Again):
            return _failed(concluded.label, concluded.detail, concluded.output)
        return await self._route(ctx, concluded)

    async def answered(self, item: StepWork, reply: Reply) -> Result:
        try:
            ctx = self._context(item)
        except ValueError as error:
            return _failed("unknown", str(error))
        concluded = await MODEL[ctx.node.task].answered(ctx, reply)
        if isinstance(concluded, Failed) and (back := self._sent_back(ctx, concluded)):
            concluded = back
        if isinstance(concluded, Done):
            await asyncio.to_thread(self.runs.note_step, item.step_id, {"went": concluded.outcome})
        if isinstance(concluded, Failed):
            return _failed(concluded.label, concluded.detail, concluded.output)
        if isinstance(concluded, Again):  # no task that asks a model asks for itself again
            return _failed(concluded.label, concluded.detail, concluded.output)
        return await self._route(ctx, concluded)

    async def done(self, item: StepWork) -> End:
        """No sandbox is left to run: carry out the platform's own tasks, or say how the
        run ended."""
        data = item.run_data
        stands = data.get("at")
        document = self.document(item)
        if not stands:
            ended = data.get("ended") or {}
            return End(
                "succeeded", str(ended.get("outcome") or "done"), ended.get("detail") or None
            )
        gathered: dict[str, Any] = {}
        node = document.node(str(stands))
        last: End | None = None
        for _hop in range(MAX_HOPS):
            if node is None or TASKS[node.task].where != "platform":
                break
            ctx = self._context(item, node)
            if ctx.dry and (ctx.task.publishes or ctx.task.approval):
                # Nothing leaves a run of the evaluation lab, whatever its flow says.
                last = End(
                    "succeeded",
                    "evaluated",
                    "The run came to where the administrator would decide. Nothing is "
                    "published in an evaluation.",
                )
                break
            ctx.item.run_data.update(gathered)
            performed = await PLATFORM[node.task].perform(ctx)
            gathered.update(performed.data)
            last = performed.end
            if last is not None:
                # What a task leaves is there for the ones after it: the pull request
                # for the checks, the checks for the merge.
                gathered.update(last.data)
            if performed.outcome is None:
                break
            target = node.next.get(performed.outcome)
            if not target:
                break
            if ctx.task.publishes or performed.settled:
                # What reached GitHub is not done twice: from here the run goes on at the
                # task after it, also when it is asked again later.
                gathered["at"] = target
            node = document.node(target)
            if ctx.task.returns and node is not None and node.task in {**STEPS, **MODEL}:
                # The run goes on in a sandbox: the platform's part is over until the
                # flow comes back to one of its tasks.
                return await self._back(item, document, node, gathered, last)
        if last is None:
            return End("succeeded", "done", None, data=gathered)
        if gathered:
            return End(
                last.state,
                last.outcome,
                last.detail,
                wait=last.wait,
                data={**gathered, **last.data},
                again=last.again,
            )
        return last

    async def _back(
        self,
        item: StepWork,
        document: Document,
        node: Node,
        gathered: dict[str, Any],
        last: End | None,
    ) -> End:
        """Go on in a sandbox after a task of the platform's own: the step that follows,
        its rounds counted afresh."""
        said = last.detail if last is not None else None
        spent = await asyncio.to_thread(self._spent, item, document)
        if spent is not None:
            return End("failed", "over_budget", f"{said or ''} {spent}".strip(), data=gathered)
        given: dict[str, Any] = {"round": 1, "seen": []}
        if TASKS[node.task].account and node.params.get("paid") in PAID_BY_KEY:
            given["paid"] = str(node.params["paid"])
        ran = {**(item.run_data.get("ran") or {}), **(gathered.get("ran") or {})}
        provider = routing.provider_for(node, ran, again=False, agents=await self._agents(document))
        return End(
            "running",
            last.outcome if last is not None else "going_on",
            said,
            # Nothing of the platform's is left to do until the flow comes back to it.
            data={**gathered, "at": None},
            follow=Follow(node.id, provider, given),
        )

    async def ended(self, item: StepWork) -> None:
        await self.services.checkouts.ended(item)

    # --- where a task's outcome leads ----------------------------------------------------

    @staticmethod
    def _provider(node: Node, ran: dict[str, Any], *, again: bool) -> str | None:
        return routing.provider_for(node, ran, again=again)

    def _spent(self, item: StepWork, document: Document) -> str | None:
        """Why no further task may start for the run, when its budget is used up."""
        minutes = catalogue.budget("minutes", document.budgets)
        took = self.runs.minutes_running(item.run_id)
        if minutes is not None and took > minutes:
            return (
                f"The run has taken {took} minutes; its flow allows {minutes}. "
                "No further task is started."
            )
        tokens = catalogue.budget("tokens", document.budgets)
        if tokens is not None:
            used = self.runs.tokens_used(item.run_id)
            if used > tokens:
                return (
                    f"The run's agents have used {used:,} tokens; its flow allows "
                    f"{tokens:,}. No further task is started."
                )
        dollars = catalogue.budget("dollars", document.budgets)
        if dollars is not None:
            cost = self.runs.cost_of(item.run_id)
            if cost > dollars:
                return (
                    f"The run's questions to models have cost ${cost:,.2f}; its flow "
                    f"allows ${dollars:,}. No further task is started."
                )
        return None

    @staticmethod
    def _sent_back(ctx: Context, failed: Failed) -> Done | None:
        """A run that was sent back goes back when the step under way has ended, however
        it ended: a step that fails, such as a scan that finds a credential in the change,
        does not end the run then, it is routed back like any other outcome. That is what
        a send-back is for: the step is taken again with the notes it was given."""
        if ctx.dry:
            return None
        sent = ctx.item.run_data.get("send_back")
        if not isinstance(sent, dict) or ctx.document.node(str(sent.get("to") or "")) is None:
            return None
        return Done(
            outcome=failed.label,
            label=failed.label,
            detail=f"{failed.detail} The run was sent back to {sent.get('to')}, and goes there.",
            output=failed.output,
        )

    async def _route(self, ctx: Context, done: Done) -> Result:
        item, document, node = ctx.item, ctx.document, ctx.node
        verdict = Verdict(True, done.label, done.detail)
        data = dict(done.data)
        if ctx.task.account and item.provider:
            data["ran"] = routing.ran_on(item.run_data.get("ran") or {}, node, item.provider)
        round_number = int(item.input.get("round") or 1)
        # A run that was sent back goes back here, once, whatever this task leads to: to
        # a task of its flow, as a round like any other, so the rounds it has still hold.
        sent = None if ctx.dry else item.run_data.get("send_back")
        back = document.node(str(sent.get("to") or "")) if isinstance(sent, dict) else None
        if back is not None and isinstance(sent, dict):
            node = replace(node, next={**node.next, done.outcome: back.id})
            data["send_back"] = None
            used = getattr(self.runs, "amendment_used", None)
            if used is not None:
                await asyncio.to_thread(used, item.run_id, str(sent.get("amendment") or ""))
        to = routing.follow(
            document,
            node,
            done.outcome,
            seen=[*(item.input.get("seen") or [])],
            each=dict(item.input.get("each") or {}),
            round_number=round_number,
            known={**item.run_data, **data},
            rounds=routing.rounds_allowed(document, item.run_data),
            loops=dict(item.input.get("loops") or {}),
        )
        # How each task ended so far: what an If further on may ask about.
        data["went"] = to.went(item.run_data.get("went"), node.id, done.outcome)
        if to.passed:
            # Which way each If went, and what it asked: shown with the step it followed.
            chose = [
                {
                    "task": passed,
                    "way": way,
                    "asked": conditions.words(chooser.params.get("condition")),
                }
                for passed, way in to.passed
                if (chooser := document.node(passed)) is not None and chooser.task == "control.when"
            ]
            if chose:
                await asyncio.to_thread(self.runs.note_step, item.step_id, {"chose": chose})
        if to.kind == "loop":
            return _failed("loop", "The flow went round without reaching a task.", done.output)
        if to.kind == "end":
            # The flow ends here.
            data["at"] = None
            data["ended"] = {"outcome": done.label, "detail": done.detail}
            return Result(verdict, output=done.output, data=data)
        following = document.node(str(to.target))
        if following is None:  # ``follow`` names only tasks the document has
            return _failed("unknown", f"The flow has no task {to.target}.", done.output)
        if to.kind == "platform":
            data["at"] = following.id
            # Whether deciding to publish is deciding to merge as well: said with the
            # decision, wherever it is asked for. A merge that waits for the
            # administrator's word is no part of this decision.
            known = {**item.run_data, **data}
            by_itself = bool((await without_asking_of(self.services, known)).get("merge_unasked"))
            data["merges"] = merges_after(document, following, by_itself=by_itself)
            if (
                TASKS[following.task].approval
                and not ctx.dry
                and await publishes_unasked(self.services, document, known)
            ):
                # The project is set to publish what the reader passed: no one is asked.
                data["decision"] = "publish"
                data["decided_at"] = UNASKED
                return Result(verdict, output=done.output, data=data)
            if TASKS[following.task].approval and not ctx.dry:
                return Result(
                    verdict,
                    output=done.output,
                    data=data,
                    wait=Approval.wait(document, following, {**item.run_data, **data}),
                )
            return Result(verdict, output=done.output, data=data)
        if to.kind == "last_round":
            return _failed(
                done.label,
                f"{done.detail} That was round {round_number}, the last one.",
                done.output,
            )
        if to.kind == "loop_limit":
            head = document.node(str(to.target))
            limit = catalogue.loop_steps(head.params if head is not None else {})
            return _failed(
                "loop_limit",
                f"{to.target} was asked for the next step {limit} times, which is as often "
                "as its flow allows, and the work was not done.",
                done.output,
            )
        # A task in a sandbox follows.
        spent = await asyncio.to_thread(self._spent, item, document)
        if spent is not None:
            return _failed("over_budget", spent, done.output)
        given = {**done.given, "round": to.round, "seen": list(to.seen)}
        if to.loops:
            given["loops"] = to.loops
        if to.each:
            given["each"] = to.each
        if TASKS[following.task].account and following.params.get("paid") in PAID_BY_KEY:
            # The step's client is paid by an API key: it is given an account with one.
            given["paid"] = str(following.params["paid"])
        ran = {**(item.run_data.get("ran") or {}), **(data.get("ran") or {})}
        provider = routing.provider_for(
            following, ran, again=to.again, agents=await self._agents(document)
        )
        return Result(
            verdict,
            output=done.output,
            data=data,
            follow=(Follow(following.id, provider, given),),
        )
