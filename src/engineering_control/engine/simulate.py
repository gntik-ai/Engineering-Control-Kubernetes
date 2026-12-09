"""A flow gone through on paper.

A simulation follows a document the way the engine would, without a sandbox, an account
or a repository: each task ends with the outcome it is told to end with, or with its
usual one, and the simulation says which task comes next, which subscription it would be
given to, in which round, with which wording of its prompt, and how the run ends. The
outcomes can be chosen, or taken from a run that happened, to see how a changed flow
would have gone on from the same events.

It is the engine's own routing (``routing.follow``), so it cannot say something else
than a run would do. What it cannot say is what agents would answer.
"""

from __future__ import annotations

from typing import Any, Final

from engineering_control.engine import conditions, parts, routing, validate
from engineering_control.engine.catalogue import TASKS
from engineering_control.engine.document import Document, Node
from engineering_control.engine.prompts import CONTRACTS
from engineering_control.sandbox import deliver

MAX_STEPS: Final = 120


def _prompt(document: Document, node: Node) -> dict[str, Any] | None:
    name = TASKS[node.task].prompt
    if name is None or name not in CONTRACTS:
        return None
    overrides = document.prompts.get(name) or {}
    return {
        "name": name,
        "sha256": CONTRACTS[name].sha256(overrides),
        "changed": CONTRACTS[name].sha256(overrides) != CONTRACTS[name].sha256({}),
    }


def simulate(
    document: Document,
    *,
    outcomes: dict[str, list[str]] | None = None,
    scope: bool = True,
    entries: int = 2,
    max_rounds: int | None = None,
    known: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Go through the flow. ``outcomes`` says, by task, how its steps end, in the order
    they come; a task with none left ends with its usual outcome, and an If with none
    left is answered from what the simulation knows. ``scope`` says whether the run is
    told where to look, ``entries`` how many entries a list has that the flow goes
    through, ``max_rounds`` what a run granted more rounds would have, ``known`` what a
    run that happened knew, for the Ifs to ask about."""
    wrong = validate.errors(document)
    if not wrong:
        # What is gone through is what runs: the flow with its parts in place.
        document, _problems, _origin = parts.expand(document)
    if wrong:
        return {
            "steps": [],
            "ends": {
                "how": "invalid",
                "text": "The flow breaks a rule, so it cannot run: " + wrong[0]["text"],
            },
            "problems": wrong,
        }
    told = {name: [*ways] for name, ways in (outcomes or {}).items()}
    run_data: dict[str, Any] = {"max_rounds": max_rounds} if max_rounds else {}
    rounds = routing.rounds_allowed(document, run_data)
    # What a run that happened knew, without how its tasks ended: that is what the
    # simulation itself goes through.
    known = {name: value for name, value in (known or {}).items() if name != "went"}
    known["scope"] = {"text": "given"} if scope else {}
    ran: dict[str, Any] = {}
    steps: list[dict[str, Any]] = []
    seen: list[str] = []
    each: dict[str, int] = {}
    loops: dict[str, int] = {}
    round_number = 1
    again = False

    def ends(how: str, text: str) -> dict[str, Any]:
        agents = [step for step in steps if step["provider"]]
        return {
            "steps": steps,
            "ends": {"how": how, "text": text},
            "problems": [],
            "totals": {
                "sandboxes": sum(1 for step in steps if step["where"] == "sandbox"),
                "agents": {
                    name: sum(1 for step in agents if step["provider"] == name)
                    for name in deliver.PROVIDERS
                },
                "rounds": max((step["round"] or 1 for step in steps), default=1),
                "of_rounds": rounds,
            },
        }

    def outcome_of(node: Node) -> tuple[str, bool]:
        usual = TASKS[node.task].outcomes
        waiting = told.get(node.id) or []
        while waiting:
            way = waiting.pop(0)
            if way in usual:
                return way, False
        return usual[0], True

    def step(node: Node, outcome: str, assumed: bool, **more: Any) -> None:
        task = TASKS[node.task]
        index = next(iter(each.values()), None)
        steps.append(
            {
                "task": node.id,
                "type": node.task,
                "title": task.title,
                "where": task.where,
                "provider": None,
                "round": round_number if task.where == "sandbox" else None,
                "entry": index + 1 if index is not None and task.where == "sandbox" else None,
                "outcome": outcome,
                "assumed": assumed,
                "prompt": None,
                "times": 1,
                "note": None,
                **more,
            }
        )

    node = document.node(document.start)
    if node is not None and TASKS[node.task].where == "control":
        # A flow that starts by choosing a way: the engine starts runs at a task.
        return ends("invalid", f"The flow starts at {node.id}, which only chooses a way.")
    last = "The flow ends."
    repaired = 0
    updated = 0
    while True:
        while node is not None:
            if len(steps) >= MAX_STEPS:
                return ends("long", f"The simulation stopped after {MAX_STEPS} tasks.")
            task = TASKS[node.task]
            if task.where == "platform":
                break
            offered = routing.provider_for(node, ran, again=again)
            provider = offered.split(",")[0] if offered else None
            if provider:
                ran = routing.ran_on(ran, node, provider)
            outcome, assumed = outcome_of(node)
            times = int(node.params.get("rounds") or task.defaults().get("rounds") or 1)
            step(
                node,
                outcome,
                assumed,
                provider=provider,
                prompt=_prompt(document, node),
                times=times if "rounds" in task.defaults() else 1,
            )
            if node.task == "agent.plan_areas":
                known["areas"] = [{}] * max(0, entries) if outcome == "areas" else []
            to = routing.follow(
                document,
                node,
                outcome,
                seen=seen,
                each=each,
                round_number=round_number,
                known=known,
                rounds=rounds,
                told=told,
                loops=loops,
            )
            known["went"] = to.went(known.get("went"), node.id, outcome)
            for passed, way in to.passed:
                chooser = document.node(passed)
                if chooser is not None:
                    asks = chooser.task == "control.when"
                    step(
                        chooser,
                        way,
                        False,
                        note=conditions.words(chooser.params.get("condition")) if asks else None,
                    )
            if to.kind == "loop":
                return ends("failed", "The flow went round without reaching a task.")
            if to.kind == "end":
                return ends("ended", f"The flow ends after {node.id}, with nothing left to do.")
            if to.kind == "last_round":
                return ends(
                    "failed",
                    f"{to.target} would be gone back to once more, and round {to.round} of "
                    f"{rounds} was the last one: the run fails here.",
                )
            if to.kind == "loop_limit":
                return ends(
                    "failed",
                    f"{to.target} would be asked for the next step once more than its loop "
                    "allows: the run fails here.",
                )
            seen, each, round_number, again = list(to.seen), dict(to.each), to.round, to.again
            loops = dict(to.loops)
            node = document.node(str(to.target))

        # The platform's own tasks, after the sandboxes'.
        back = False
        came: Node | None = None
        for _hop in range(routing.MAX_HOPS):
            if node is None:
                break
            task = TASKS[node.task]
            if task.where != "platform":
                if came is None or not TASKS[came.task].returns:
                    return ends("failed", f"{node.id} cannot follow a task of the platform's own.")
                # The run goes on in a sandbox from here, its rounds counted afresh.
                back = True
                break
            came = node
            outcome, assumed = outcome_of(node)
            note = None
            if task.approval:
                note = "The run waits here until the administrator decides."
                if outcome == "discard":
                    step(node, outcome, assumed, note=note)
                    return ends("discarded", "The administrator discards the change.")
                last = "The administrator lets the change through."
            elif node.task == "deploy.argocd":
                note = "The run waits here until what was merged runs on the project's staging."
                last = (
                    "What was merged runs on staging."
                    if outcome == "deployed"
                    else "The pull request is merged. The project names no staging."
                )
            elif node.task == "staging.result":
                showed = next(
                    (
                        str(entry["outcome"])
                        for entry in reversed(steps)
                        if entry["type"] == "staging.recheck"
                    ),
                    "gone",
                )
                if showed == "shows":
                    step(node, outcome, assumed, note="The bug's issue is opened again.")
                    return ends(
                        "failed",
                        "Staging still shows the bug with the fix on it: its issue is opened "
                        "again and the queue is held.",
                    )
                last = (
                    "Staging no longer shows the bug: its issue says so and stays closed."
                    if showed == "gone"
                    else "Staging did not say whether the bug is gone: its issue says so."
                )
            elif task.merges:
                last = "The pull request is merged."
            elif node.task == "github.update":
                last = "The pull request is brought up to date with the branch it is for."
            elif task.adds:
                last = "The repair is added to the pull request."
            elif task.publishes:
                last = "The change is published as a pull request."
            elif node.task == "github.checks":
                note = "The run waits here until GitHub's checks have finished."
                if outcome == "failed" and not node.next.get("failed"):
                    step(node, outcome, assumed, note=note)
                    return ends(
                        "failed",
                        "GitHub's checks fail on the pull request. It stays open and nothing "
                        "is merged.",
                    )
                last = (
                    "GitHub's checks pass on the pull request."
                    if outcome == "passed"
                    else "The pull request conflicts with the branch it is for."
                    if outcome == "conflicts"
                    else "GitHub's checks fail on the pull request."
                )
            elif node.task == "github.rerun":
                last = (
                    "The failed checks are run again."
                    if outcome == "again"
                    else "The failed checks were run again once already."
                )
            elif node.task == "github.failed_check":
                allowed = int(node.params.get("rounds", task.defaults().get("rounds") or 0))
                if repaired >= allowed:
                    step(node, outcome, assumed, note="The repairs the flow allows are used up.")
                    return ends(
                        "failed",
                        f"GitHub's checks are still red after {repaired} "
                        f"repair{'s' if repaired != 1 else ''}: the run stops, and the pull "
                        "request stays open.",
                    )
                repaired += 1
                note = "The failing jobs' logs are read and left for the agent that repairs."
                last = "What failed on the pull request is read."
            elif node.task == "github.conflicts":
                allowed = int(node.params.get("rounds", task.defaults().get("rounds") or 0))
                if updated >= allowed:
                    step(node, outcome, assumed, note="The updates the flow allows are used up.")
                    return ends(
                        "failed",
                        f"The pull request conflicts again after {updated} "
                        f"update{'s' if updated != 1 else ''}: the run stops, and the pull "
                        "request stays open.",
                    )
                updated += 1
                note = "How far the branch has moved on is read; no model is asked."
                last = "The pull request is to be brought up to date."
            elif node.task == "findings.propose":
                last = "Confirmed findings are proposed to the backlog."
            elif node.task == "proposals.propose":
                last = "Approved proposals are proposed to the backlog."
            step(node, outcome, assumed, note=note)
            target = node.next.get(outcome)
            node = document.node(target) if target else None
        if not back or node is None:
            break
        if len(steps) >= MAX_STEPS:
            return ends("long", f"The simulation stopped after {MAX_STEPS} tasks.")
        seen, each, loops, round_number, again = [], {}, {}, 1, False
    return ends("done", last)


def recorded(steps: list[dict[str, Any]], data: dict[str, Any]) -> dict[str, list[str]]:
    """How the steps of a run that happened ended, by task, in the order they came: what
    a simulation can be told to go by. A step that was given again to another account,
    or run once more by its own task, did not end with an outcome of the flow."""
    found: dict[str, list[str]] = {}
    for entry in steps:
        way = (entry.get("input") or {}).get("went")
        if way:
            found.setdefault(str(entry.get("name")), []).append(str(way))
    decision = data.get("decision")
    if decision in ("publish", "discard") and data.get("at"):
        found.setdefault(str(data["at"]), []).append(str(decision))
    return found
