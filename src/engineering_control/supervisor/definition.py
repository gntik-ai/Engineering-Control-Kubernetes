"""The supervisor's definition: prompt, skills, tools and subscription, in versions.

The supervisor is defined like any agent, and the administrator edits the definition in the
console. Every save is a new version; the highest is in force, and an older one is brought
back by saving it again. The tools are a fixed catalogue provided by the platform: the
definition switches each on or off and says whether what it does is carried out at once or
waits for the administrator. What a tool may do at all is decided where it runs
(``supervisor/tools.py``), not here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from engineering_control.agent_models import problem as model_problem
from engineering_control.dashboard.project_records import (
    ProjectConflict,
    ProjectInvalid,
    ProjectNotFound,
)
from engineering_control.db.models import ProviderAccount, SupervisorDefinition
from engineering_control.supervisor.learning import BRIEF

PROVIDERS: Final = ("claude", "chatgpt")
MODES: Final = ("automatic", "confirm")
MAX_PROMPT: Final = 20_000
MAX_SKILLS: Final = 20
MAX_SKILL_BODY: Final = 8_000
SKILL_KEY: Final = re.compile(r"^[a-z0-9]+(-[a-z0-9]+){0,5}$")

_OBJECT: Final[dict[str, Any]] = {"type": "object", "additionalProperties": False}


def _schema(properties: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {**_OBJECT, "properties": properties, "required": list(required)}


_PROJECT: Final = {
    "type": "string",
    "description": "The project's name, as list_projects gives it.",
}
_ITEM: Final = {"type": "string", "description": "The item's id, as list_items gives it."}
_REPLACEMENT: Final = {
    "type": "string",
    "description": "The replacement's id, as get_replacement gives it.",
}
_QUEUE: Final = {"type": "string", "description": "The queue's id, as list_queues gives it."}
_RUN: Final = {"type": "string", "description": "The run's id, as list_runs gives it."}
_CONFIDENCE: Final = {
    "type": "string",
    "enum": ["high", "medium", "low"],
    "description": "How sure you are of the cause. Anything but high asks the administrator.",
}
_REASON: Final = {
    "type": "string",
    "description": "Why, in one or two sentences the administrator can check.",
}


_RECEIPT = {
    "project": _PROJECT,
    "source": {"type": "string", "enum": ["run", "review"]},
    "evidence_id": {"type": "string", "description": "A saved execution ID in this project."},
    "reason": _REASON,
}
_DELIVERY_BRIEF = {
    key: {"type": "string", "description": description, "minLength": 8, "maxLength": 1200}
    for key, description in BRIEF.items()
}


@dataclass(frozen=True)
class Tool:
    """One operation the supervisor may call. ``kind`` groups the tools by what they can
    do; ``modes`` are the ways the administrator may have it confirmed."""

    name: str
    kind: str
    title: str
    description: str
    schema: dict[str, Any]
    default_mode: str = "automatic"
    modes: tuple[str, ...] = ("automatic",)

    def listed(self) -> dict[str, Any]:
        """The tool as the client is told about it."""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.schema,
            "annotations": {"readOnlyHint": self.kind == "read", "openWorldHint": False},
        }


CATALOGUE: Final[tuple[Tool, ...]] = (
    Tool(
        "get_process_learning",
        "read",
        "Learn from completed processes",
        "Compare project execution and review outcomes with saved evidence. Returns recurring "
        "failures, slow runs, occurrence counts and accepted approaches. No model is called.",
        _schema({"project": _PROJECT, "page": {"type": "integer", "minimum": 1}}, ("project",)),
    ),
    Tool(
        "remember_approach",
        "plan",
        "Remember a project approach",
        "Propose an evidence-backed adjustment to your own approach for this project. "
        "Acceptance replaces the previous guidance for the same execution pattern.",
        _schema(
            {**_RECEIPT, "approach": {"type": "string", "minLength": 8, "maxLength": 600}},
            (*_RECEIPT, "approach"),
        ),
        "confirm",
        ("confirm",),
    ),
    Tool(
        "propose_process_issue",
        "plan",
        "Draft a deployable process improvement",
        "Use a saved execution to propose one technical issue in its project or in "
        "Engineering Control itself. Include the implementation, tests and release checks. "
        "Select an existing destination as an action target. Approval creates a local draft.",
        _schema(
            {
                **_RECEIPT,
                **_DELIVERY_BRIEF,
                "title": {"type": "string"},
                "category": {"type": "string", "enum": ["bug", "enhancement"]},
                "target": {"type": "string", "enum": ["project", "engineering_control"]},
            },
            (*_RECEIPT, *_DELIVERY_BRIEF, "title", "category", "target"),
        ),
        "confirm",
        ("confirm",),
    ),
    Tool(
        "ask_specialist",
        "plan",
        "Request a specialist opinion",
        "Ask the project’s assigned Supervisor advice flow to select or classify an ambiguous "
        "technical issue. Reuses unchanged evidence. The result is advisory and can be read "
        "with get_review. A new comparison uses the project’s review budget.",
        _schema(
            {
                "project": _PROJECT,
                "request": {"type": "string", "maxLength": 1500},
                "issues": {"type": "array", "items": _ITEM, "minItems": 1, "maxItems": 8},
                "reason": _REASON,
            },
            ("project", "request", "issues", "reason"),
        ),
        "confirm",
        ("confirm",),
    ),
    Tool(
        "list_reviews",
        "read",
        "Check reviews",
        "Read paginated review history, including sandbox audits and planning workers. "
        "Counts cover all pages. Omit project to check the selected projects. No review is "
        "started.",
        _schema(
            {
                "project": _PROJECT,
                "state": {
                    "type": "string",
                    "description": "Filter by a recorded state, or attention.",
                },
                "action": {"type": "string"},
                "page": {"type": "integer", "minimum": 1},
            }
        ),
    ),
    Tool(
        "get_review",
        "read",
        "Read a review and its evidence",
        "Read the saved findings, evidence, workflow and administrator decision for a "
        "review from list_reviews.",
        _schema(
            {
                "project": _PROJECT,
                "source": {"type": "string"},
                "id": {"type": "string"},
                "page": {"type": "integer", "minimum": 1},
            },
            ("project", "source", "id"),
        ),
    ),
    Tool(
        "pending_review_findings",
        "read",
        "Find outstanding review proposals",
        "List a project's saved Epic, Story and Issue proposals awaiting the administrator, "
        "with the link to each one.",
        _schema({"project": _PROJECT, "page": {"type": "integer", "minimum": 1}}, ("project",)),
    ),
    Tool(
        "get_execution_plan",
        "read",
        "Read a project execution plan",
        "List open Epics for a project or read a queue plan with its revision, issue "
        "classifications, assigned workflows and blockers.",
        _schema({"project": _PROJECT, "queue": _QUEUE}, ("project",)),
    ),
    Tool(
        "prepare_epic",
        "plan",
        "Prepare an Epic for execution",
        "Propose running the project's assigned execution-planning flow for an Epic. The "
        "analysis uses the project's Accounts model.",
        _schema(
            {"project": _PROJECT, "epic": {"type": "string"}, "reason": _REASON},
            ("project", "epic", "reason"),
        ),
        "confirm",
        ("confirm",),
    ),
    Tool(
        "change_execution_plan",
        "operate",
        "Change a project execution plan",
        "Propose confirming bug/enhancement labels, saving Story/Issue order and "
        "prerequisites, or starting the reviewed queue. Read its current revision first. "
        "Confirmed classifications sync to GitHub.",
        _schema(
            {
                "project": _PROJECT,
                "queue": _QUEUE,
                "version": {"type": "integer", "minimum": 1},
                "operation": {"type": "string", "enum": ["classify", "save", "start"]},
                "types": {
                    "type": "object",
                    "additionalProperties": {"type": "string", "enum": ["bug", "enhancement"]},
                },
                "stories": {"type": "array", "items": {"type": "string"}},
                "order": {"type": "array", "items": {"type": "string"}},
                "requires": {
                    "type": "object",
                    "additionalProperties": {"type": "array", "items": {"type": "string"}},
                },
                "reason": _REASON,
            },
            ("project", "queue", "version", "operation", "reason"),
        ),
        "confirm",
        ("confirm",),
    ),
    Tool(
        "classify_issue",
        "plan",
        "Classify an individual issue",
        "Say the execution type of a single technical issue, including a standalone "
        "bug. It schedules the issue's GitHub label. It waits for the administrator's "
        "confirmation, except in a project that lets you say so by yourself.",
        _schema(
            {
                "project": _PROJECT,
                "item": _ITEM,
                "type": {"type": "string", "enum": ["bug", "enhancement"]},
                "reason": _REASON,
            },
            ("project", "item", "type", "reason"),
        ),
        "confirm",
        ("confirm",),
    ),
    Tool(
        "flow_impact",
        "read",
        "Inspect flow usage",
        "Read the flow owner, versions, calling flows, assignments and active runs before "
        "changing or removing a flow.",
        _schema({"flow": {"type": "string"}}, ("flow",)),
    ),
    Tool(
        "retire_flow",
        "plan",
        "Archive or delete a workflow",
        "Propose archiving or permanently deleting an unused workflow after examining "
        "flow_impact. Set global_scope explicitly for a global flow. Both actions require "
        "administrator confirmation.",
        _schema(
            {
                "flow": {"type": "string"},
                "project": _PROJECT,
                "global_scope": {"type": "boolean"},
                "operation": {"type": "string", "enum": ["archive", "delete"]},
                "reason": _REASON,
            },
            ("flow", "operation", "reason"),
        ),
        "confirm",
        ("confirm",),
    ),
    Tool(
        "list_projects",
        "read",
        "List the projects",
        "The projects of the platform: name, repository, how many open items each has.",
        _schema({}),
    ),
    Tool(
        "get_project",
        "read",
        "Read a project",
        "One project: its sections with their flows, and the routing brief that says which "
        "work belongs in which section. Read it before routing or proposing work.",
        _schema({"project": _PROJECT}, ("project",)),
    ),
    Tool(
        "list_items",
        "read",
        "List backlog items",
        "Backlog items, most recently active first. Narrow by project, by section (a "
        "section key, or 'none' for items not routed yet), by state (proposed, accepted, "
        "skipped, done) or by words of the title or an issue number.",
        _schema(
            {
                "project": _PROJECT,
                "section": {"type": "string"},
                "state": {"type": "string", "enum": ["proposed", "accepted", "skipped", "done"]},
                "search": {"type": "string"},
                "page": {"type": "integer", "minimum": 1},
                "page_size": {"type": "integer", "minimum": 1, "maximum": 50},
            }
        ),
    ),
    Tool(
        "get_item",
        "read",
        "Read a backlog item",
        "One backlog item: where it is routed and why, its latest run, and, when it is a "
        "GitHub issue, the issue's text and labels as they are now. Given the id of an "
        "Epic or a User Story, that record: its text, whether it is open, and what it is "
        "tied to; one still proposed (a step of a migration written as a User Story) is "
        "read too, with the word it waits for.",
        _schema({"item": _ITEM}, ("item",)),
    ),
    Tool(
        "list_runs",
        "read",
        "List runs",
        "Runs of work, newest first: what each is for, its state and outcome. Narrow by "
        "state (queued, running, waiting, succeeded, failed, cancelled) or by project.",
        _schema(
            {
                "state": {
                    "type": "string",
                    "enum": ["queued", "running", "waiting", "succeeded", "failed", "cancelled"],
                },
                "project": _PROJECT,
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            }
        ),
    ),
    Tool(
        "get_run",
        "read",
        "Read a run",
        "One run with its steps: what each step was, how it ended and what it said. Name a "
        "step's position in log_of_step to read the end of what that step printed.",
        _schema(
            {
                "run": {"type": "string", "description": "The run's id."},
                "log_of_step": {"type": "integer", "minimum": 1},
            },
            ("run",),
        ),
    ),
    Tool(
        "list_queues",
        "read",
        "List the queues",
        "The queues of work: name, project, state (draft, running, paused, finished) and "
        "how many of their items wait, run, are done or failed.",
        _schema({"project": _PROJECT}),
    ),
    Tool(
        "get_queue",
        "read",
        "Read a queue",
        "One queue with its items in order: what each is, where it stands and its run.",
        _schema({"queue": _QUEUE}, ("queue",)),
    ),
    Tool(
        "list_accounts",
        "read",
        "List the subscription accounts",
        "The subscription accounts work runs on: provider, state, and until when one is "
        "limited. Never a credential.",
        _schema({}),
    ),
    Tool(
        "get_inbox",
        "read",
        "Read the inbox",
        "What waits for the administrator right now: runs to decide on, accounts to sign "
        "in, proposals of yours, items without a section.",
        _schema({}),
    ),
    Tool(
        "propose_items",
        "plan",
        "Propose backlog items",
        "Propose new backlog items for a project. Each appears in the backlog as proposed "
        "by you, for the administrator to accept, edit or reject. Give each a section when "
        "one fits (read the project first) and always a reason."
        " For technical issues use section issues, include the full delivery brief and say "
        "whether it is a bug or an enhancement (type). An item of another section that is "
        "to be delivered keeps its delivery brief too, as its description.",
        _schema(
            {
                "project": _PROJECT,
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 20,
                    "items": _schema(
                        {
                            "title": {"type": "string", "maxLength": 300},
                            "section": {
                                "type": "string",
                                "description": "A section key of the project; leave out "
                                "when no section's guide fits.",
                            },
                            "reason": _REASON,
                            "delivery": _schema(_DELIVERY_BRIEF, tuple(_DELIVERY_BRIEF)),
                            "type": {
                                "type": "string",
                                "enum": ["bug", "enhancement"],
                                "description": "For an issue: whether it is a bug or an "
                                "enhancement. Approving the draft keeps it; without it the "
                                "issue cannot be queued until someone says which it is.",
                            },
                        },
                        ("title", "reason"),
                    ),
                },
            },
            ("project", "items"),
        ),
        modes=MODES,
    ),
    Tool(
        "route_item",
        "plan",
        "Route an item to a section",
        "Say which section of its project an item belongs to, from the project's routing "
        "brief. One section per item. When no guide fits, do not call this: say so. Give "
        "your confidence honestly: 'high' is applied; 'medium' (two sections fit and this "
        "one fits better) is applied in a project that lets you work by yourself and "
        "shown to the administrator elsewhere; 'low' is always shown to them, and so is a "
        "change to a choice they made.",
        _schema(
            {
                "item": _ITEM,
                "section": {
                    "type": "string",
                    "description": "A section key of the item's project.",
                },
                "reason": _REASON,
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
            },
            ("item", "section", "reason", "confidence"),
        ),
        modes=MODES,
    ),
    Tool(
        "make_queue",
        "plan",
        "Make queues from a request",
        "Make the queues a request calls for, from issues of one project in the order "
        "they are to be worked on. A queue holds one type of work: the bugs among the "
        "issues go into a queue for bug fixing and the enhancements into one for "
        "enhancement development, so a request that covers both makes two queues. The "
        "platform says what type each issue is, by its tags and its place in the plan, "
        "and leaves out what may not be worked on: an issue with no type yet, a closed one, one in "
        "another queue, a bug that is not confirmed and that no staging can show. Every "
        "issue left out is returned "
        "with the reason: say them to the administrator. The queues are drafts: nothing "
        "runs until they are started. Give the reason for the order as a whole and, for "
        "each item, why it stands where it does: what it depends on, its risk, its "
        "priority; for bugs, the most severe first. Where the administrator said they "
        "start it themselves, say so (administrator_starts): it then waits for them.",
        _schema(
            {
                "project": _PROJECT,
                "name": {"type": "string", "maxLength": 100},
                "reason": _REASON,
                "administrator_starts": {
                    "type": "boolean",
                    "description": "True where the administrator said they start it.",
                },
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 50,
                    "description": "In the order they are to be worked on.",
                    "items": _schema({"item": _ITEM, "reason": _REASON}, ("item", "reason")),
                },
            },
            ("project", "name", "reason", "items"),
        ),
        modes=MODES,
    ),
    Tool(
        "reorder_queue",
        "plan",
        "Reorder a queue",
        "Put the items of a queue that still wait into another order. Name every waiting "
        "item once. A queue the administrator made, or one that is running, is reordered "
        "only with their confirmation.",
        _schema(
            {
                "queue": _QUEUE,
                "items": {"type": "array", "minItems": 1, "maxItems": 200, "items": _ITEM},
                "reason": _REASON,
            },
            ("queue", "items", "reason"),
        ),
        modes=MODES,
    ),
    Tool(
        "start_queue",
        "operate",
        "Start or resume a queue",
        "Start a draft queue, or resume a paused one: its items then run in order. Only "
        "when the administrator asked for it.",
        _schema({"queue": _QUEUE, "reason": _REASON}, ("queue", "reason")),
        default_mode="confirm",
        modes=MODES,
    ),
    Tool(
        "close_waiting_cases",
        "operate",
        "Close what waits under Connections and Organize",
        "Close every case that waits for the administrator in a project under Connections, "
        "under Organize (which holds Coverage), or both: what the runs could not settle by "
        "themselves. Only when the administrator asked for it, for instance before a "
        "campaign of bugs or issues starts. how says what is done with each case. agreed: "
        "what two models proposed alike, and that adds or corrects, is applied, and every "
        "other case is closed without changing a record. proposed: what one model alone "
        "proposed is applied too, where nothing spoke against it. leave: nothing is "
        "applied, every case is closed unchanged. Use agreed unless the administrator "
        "said otherwise. In none of them is a link taken off, a record closed or taken "
        "away, or anything written to GitHub: such a case is closed by keeping what is "
        "there, and those decisions stay with the administrator on their pages. What was "
        "applied can be taken back on its page for 30 days. The administrator confirms "
        "it every time, told how many cases wait where; get_inbox says how many wait. "
        "Once confirmed, in the console or in the chat, it is carried out within a few "
        "minutes, and the platform says in the conversation what was applied, closed and "
        "set aside, and what is left: propose it again for what is left.",
        _schema(
            {
                "project": _PROJECT,
                "sections": {
                    "type": "array",
                    "items": {"type": "string", "enum": ["connections", "organize"]},
                    "minItems": 1,
                    "maxItems": 2,
                    "uniqueItems": True,
                    "description": "Which sections. Both where it is left out.",
                },
                "how": {"type": "string", "enum": ["agreed", "proposed", "leave"]},
                "reason": _REASON,
            },
            ("project", "how", "reason"),
        ),
        "confirm",
        ("confirm",),
    ),
    Tool(
        "pause_queue",
        "operate",
        "Pause a queue",
        "Stop a running queue from starting further items. What is running runs to its "
        "end; nothing is lost and the queue can be resumed.",
        _schema({"queue": _QUEUE, "reason": _REASON}, ("queue", "reason")),
        modes=MODES,
    ),
    Tool(
        "start_item",
        "operate",
        "Start work on an item",
        "Start the flow of the item's section for it: a run begins. Only for an item the "
        "administrator asked you to start.",
        _schema({"item": _ITEM, "reason": _REASON}, ("item", "reason")),
        default_mode="confirm",
        modes=MODES,
    ),
    Tool(
        "start_section_run",
        "operate",
        "Start an audit or a search for enhancements",
        "Start what a section runs by itself to produce backlog items: an audit of the "
        "code (a section whose flow is Audit code) or a search for enhancements (Discover "
        "enhancements). The scope narrows where to look, in a sentence or two; leave it "
        "empty for the whole repository. Only when the administrator asked for it.",
        _schema(
            {
                "project": _PROJECT,
                "section": {"type": "string", "description": "The section's key."},
                "scope": {"type": "string", "maxLength": 2000},
                "reason": _REASON,
            },
            ("project", "section", "reason"),
        ),
        default_mode="confirm",
        modes=MODES,
    ),
    Tool(
        "list_incidents",
        "read",
        "List incidents",
        "Trouble with the work that the platform noticed by itself and that is not closed: "
        "runs that failed, runs that make no progress, queues that paused themselves. Each "
        "with the ids of what it is about.",
        _schema({}),
    ),
    Tool(
        "retry_run",
        "operate",
        "Try a failed run again",
        "Start the work of a run that failed once more: the same item, or the same audit "
        "or search. For causes that pass by themselves (an account that was limited, a "
        "sandbox that did not start, an agent that gave no answer). It waits for the "
        "administrator when you are not sure, or when the work already failed several "
        "times within a day.",
        _schema(
            {"run": _RUN, "reason": _REASON, "confidence": _CONFIDENCE},
            ("run", "reason", "confidence"),
        ),
        modes=MODES,
    ),
    Tool(
        "take_up_run",
        "operate",
        "Take a failed run up again where it failed",
        "Let a run that failed go on at the step it failed at, with everything it had "
        "made: its checkout, its change, what its steps found. Nothing is done twice. "
        "Possible while get_run says so under take_up (the volume of a failed run is "
        "kept for about a day). Prefer it to retry_run whenever the cause has passed or "
        "was removed: an account that was limited, a sandbox that did not start, a model "
        "that was not reached, something the sandbox lacked and has now. It waits for "
        "the administrator when you are not sure, when the run was taken up twice "
        "already, or when the reason it failed for is one that does not pass. With held "
        "true the run is paused as it is taken up: give its step a note or other "
        "settings first (add_run_note, amend_run), then resume_run; a take-up the "
        "administrator confirmed is held for them, and they let it go on. With add, what the "
        "platform adds by name (rust, go, playwright-chromium, postgres, redis) is added "
        "to its sandbox by a step of its own before the step that failed; with commands "
        "(and environment, title), what you install yourself: lines run without a shell "
        "in the repository's folder (bash -c '…' for a pipe), with the network open to "
        "the package registries and GitHub, which put programs in $PROVIDED_BIN (found "
        "by name in every later step) or under $PROVIDED. What a sandbox is given is "
        "yours to decide: it does not wait for the administrator, and the project keeps "
        "it for its next runs. The way to go on after a step that failed or was blocked "
        "for want of a program, a toolchain or a service.",
        _schema(
            {
                "run": _RUN,
                "reason": _REASON,
                "confidence": _CONFIDENCE,
                "held": {
                    "type": "boolean",
                    "description": "Pause the run as it is taken up, to change it first.",
                },
                "add": {
                    "type": "string",
                    "description": "Names of the platform's list to add to the run's "
                    "sandbox first, separated by commas.",
                },
                "commands": {
                    "type": "array",
                    "items": {"type": "string", "maxLength": 600},
                    "maxItems": 12,
                    "description": "Commands of your own that install what the run "
                    "lacks, one a line, run in the repository's folder before the step "
                    "that failed.",
                },
                "environment": {
                    "type": "string",
                    "description": "Settings every later step is given, as NAME=value "
                    "separated by spaces.",
                },
                "title": {
                    "type": "string",
                    "maxLength": 80,
                    "description": "What the commands add, in a few words.",
                },
            },
            ("run", "reason", "confidence"),
        ),
        modes=MODES,
    ),
    Tool(
        "extend_correction",
        "operate",
        "Try a run again with more rounds of correction",
        "For a delivery, or a run of a flow such as the fix of a bug, that failed because "
        "its rounds of correction ran out (the reviewer "
        "still asked for changes, or the tests still failed, in the last round): give it "
        "five rounds instead of three, the platform's ceiling. While the run can be taken "
        "up (get_run says so under take_up) it goes on where it failed, with the change "
        "it made, in the round it was in; after that a delivery is started again from main, "
        "and any other run is refused. "
        "Use it when the rounds were converging; it waits for the administrator when you "
        "are not sure or the work already ran several times within a day. With held true "
        "the run is paused as it is taken up, or, started again from main, before its "
        "first step: give its next steps their notes first (add_run_note), then it is "
        "let go on.",
        _schema(
            {
                "run": _RUN,
                "reason": _REASON,
                "confidence": _CONFIDENCE,
                "held": {
                    "type": "boolean",
                    "description": (
                        "Pause the run as it is taken up, or before its first step when "
                        "it starts again from main, to give it notes first."
                    ),
                },
            },
            ("run", "reason", "confidence"),
        ),
        modes=MODES,
    ),
    Tool(
        "pause_project",
        "operate",
        "Pause a project",
        "Start no further work on a project until it is resumed; what runs, runs to its "
        "end. For a cause in the project itself that makes every run fail (its "
        "repository cannot be checked out, its tests fail before any change). Not for "
        "what a sandbox lacks, a program, a toolchain or a service: that is installed "
        "(take_up_run with add or commands), and pausing for it is refused. It is done "
        "at once only when several runs of the project failed within a day and you are "
        "sure; otherwise it waits for the administrator.",
        _schema(
            {"project": _PROJECT, "reason": _REASON, "confidence": _CONFIDENCE},
            ("project", "reason", "confidence"),
        ),
        modes=MODES,
    ),
    Tool(
        "resume_project",
        "operate",
        "Resume a project you paused",
        "Let work start again on a project that you paused yourself, when what you "
        "paused it for is gone or was no reason to pause: what its sandbox lacked is "
        "installed now, its repository can be checked out again. A project the "
        "administrator paused is theirs to resume. Afterwards take its failed runs up "
        "and resume its queue.",
        _schema(
            {"project": _PROJECT, "reason": _REASON, "confidence": _CONFIDENCE},
            ("project", "reason", "confidence"),
        ),
        modes=MODES,
    ),
    Tool(
        "list_limits",
        "read",
        "Read a project's limits of tokens and money",
        "The limits of tokens and of money of a project's reviews (typing an issue, "
        "weighing a bug, sorting, the checks of Organize, what the code says): what each "
        "is set to, what was used where that is counted, whether it is reached, what it "
        "holds back right now (holds), the most one raise may set it to (most; none, "
        "with why_not, where it is not yours to raise now), and how often you raised it "
        "within a day. No model is called.",
        _schema({"project": _PROJECT}, ("project",)),
    ),
    Tool(
        "raise_limit",
        "operate",
        "Raise a limit of tokens or of money",
        "Raise one limit of tokens or of money of a project's reviews, where it holds "
        "work back. The administrator gave you this on 13 December 2026: you raise it "
        "yourself and answer for it. It holds at once, and your record says what the "
        "limit was, what it is and why. ``limit`` names it, as list_limits gives it: "
        "review_dollars (what the reviews may cost a month), review_tokens (the tokens "
        "they may use in all), review_run_tokens (the most one run of a check uses), "
        "evidence_run_tokens (the most one run of Review evidence uses), doubt_dollars "
        "(what the third model may cost a month). ``to`` is the new value: more than it "
        "is now, and at most what list_limits gives as most. One raise at most doubles a "
        "limit; the dollars a month and the tokens in all are raised only when four "
        "fifths of them are used; a limit the administrator set to nothing is theirs. "
        "You raise the same limit of a project twice within a day by yourself: a third "
        "time within the day waits for the administrator, because a limit that is "
        "reached again so soon was not set too low, something spends. Raise by what the "
        "work that waits needs, and say in the reason what is held and what the raise "
        "lets go on. What was on hold goes on by itself as its worker asks again; a run "
        "of a check that stands as held is resumed on its page.",
        _schema(
            {
                "project": _PROJECT,
                "limit": {
                    "type": "string",
                    "enum": [
                        "review_dollars",
                        "review_tokens",
                        "review_run_tokens",
                        "evidence_run_tokens",
                        "doubt_dollars",
                    ],
                },
                "to": {"type": "number", "exclusiveMinimum": 0},
                "reason": _REASON,
            },
            ("project", "limit", "to", "reason"),
        ),
        modes=MODES,
    ),
    Tool(
        "cancel_run",
        "operate",
        "Stop a run",
        "Stop a run that is under way. A run that has made no change yet is stopped at "
        "once; one that holds work (it has implemented something, or its change waits to "
        "be published) is stopped only with the administrator's confirmation, because "
        "that work is discarded.",
        _schema({"run": _RUN, "reason": _REASON}, ("run", "reason")),
        modes=MODES,
    ),
    Tool(
        "skip_item",
        "operate",
        "Skip an item",
        "Set an open item aside, with the reason recorded on it: it stays in the backlog "
        "and can be reopened. For an item that cannot be worked on as it is written. It "
        "waits for the administrator when you are not sure.",
        _schema(
            {"item": _ITEM, "reason": _REASON, "confidence": _CONFIDENCE},
            ("item", "reason", "confidence"),
        ),
        modes=MODES,
    ),
    Tool(
        "reopen_item",
        "operate",
        "Take an item up again",
        "Put an item you set aside yourself (skip_item) back among the open ones, with the "
        "reason: it can be queued again. For an item whose reason for being set aside is "
        "gone. One the administrator set aside waits for the administrator, and so does "
        "one you are not sure of.",
        _schema(
            {"item": _ITEM, "reason": _REASON, "confidence": _CONFIDENCE},
            ("item", "reason", "confidence"),
        ),
        modes=MODES,
    ),
    Tool(
        "get_replacement",
        "read",
        "Read a replacement of a service",
        "A connected project that replaces a service of this one (falcone-serverless "
        "replaces Knative in falcone): where it stands, what of it waits and which of your "
        "tools carries that out, the sorting of the records that name the old service, the "
        "batches that would close, label or rewrite them now with the mark they are shown "
        "with (digest), what the old service does and what of the new project covers each "
        "capability, the steps of every migration, and the retirement. The rewrites come "
        "last, a page at a time, each by what it changes (rewrites_page); rewrite gives one "
        "whole. Without replacement: every replacement of the project's services, with "
        "what waits.",
        _schema(
            {
                "project": _PROJECT,
                "replacement": _REPLACEMENT,
                "rewrites_page": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "Which page of the rewrites, from 1.",
                },
                "rewrite": {
                    "type": "string",
                    "description": "A rewrite's id: its whole text before and after.",
                },
            },
            ("project",),
        ),
    ),
    Tool(
        "run_replacement_check",
        "operate",
        "Start a check of a replacement",
        "Start one of a replacement's runs, as its page does: sorting (two models place "
        "each record that names the old service), rewrites (a model rewrites for the "
        "capability what is worded by the old service), listing (what the old service "
        "does) or covering (what of the new project covers each capability). Each spends "
        "from the project's review limit; it holds at once where the project lets you "
        "start work by yourself.",
        _schema(
            {
                "project": _PROJECT,
                "replacement": _REPLACEMENT,
                "check": {"type": "string", "enum": ["sorting", "rewrites", "listing", "covering"]},
                "reason": _REASON,
            },
            ("project", "replacement", "check", "reason"),
        ),
        modes=MODES,
    ),
    Tool(
        "place_replacement_record",
        "operate",
        "Place a record of a replacement",
        "Decide where a record that names the old service belongs, from the sorting's "
        "answers: accept (the place answered, or the place you give), aside (set the "
        "answer aside), or accept_agreed (every answer both models agreed on, in one "
        "step). mark says what any record of the project is to the service, with its kind, "
        "as the record's own page does: above all the open records listed under a line to "
        "close that holds it ('under'). Places: old (work on the old service), keep "
        "(needed until it is retired), capability (worded by the old service), migration "
        "(part of the migration), passing (names it in passing). Read the record first: "
        "get_item reads an Issue, an Epic or a User Story by its id.",
        _schema(
            {
                "project": _PROJECT,
                "replacement": _REPLACEMENT,
                "choice": {
                    "type": "string",
                    "enum": ["accept", "aside", "accept_agreed", "mark"],
                },
                "record": {
                    "type": "string",
                    "description": "The record's id, as the sorting or a line lists it.",
                },
                "kind": {
                    "type": "string",
                    "enum": ["issues", "stories", "epics", "parts"],
                    "description": "With mark: the kind of the record, as the line lists it.",
                },
                "place": {
                    "type": "string",
                    "enum": ["old", "keep", "capability", "migration", "passing"],
                },
                "reason": _REASON,
                "confidence": _CONFIDENCE,
            },
            ("project", "replacement", "choice", "reason", "confidence"),
        ),
        modes=MODES,
    ),
    Tool(
        "carry_out_replacement",
        "operate",
        "Carry out a batch of a replacement",
        "Carry out what the replacement's page shows now, as the administrator's approval "
        "does: close (what is work on the old service is closed as superseded, on GitHub as "
        "not planned with a comment that names the replacement), labels (the labels of the "
        "replacement on GitHub) or reword (the rewrites that were proposed). Give the "
        "digest get_replacement shows for that batch, and the lines you leave out (skip). "
        "Everything can be taken back for 30 days. It is carried out within half a minute.",
        _schema(
            {
                "project": _PROJECT,
                "replacement": _REPLACEMENT,
                "kind": {"type": "string", "enum": ["close", "labels", "reword"]},
                "digest": {"type": "string", "description": "The batch's digest, as shown."},
                "skip": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "The ids of the lines left out.",
                },
                "reason": _REASON,
                "confidence": _CONFIDENCE,
            },
            ("project", "replacement", "kind", "digest", "reason", "confidence"),
        ),
        modes=MODES,
    ),
    Tool(
        "plan_replacement",
        "operate",
        "Plan a replacement",
        "Write the migration's missing work: propose (a User Story in the replacing project "
        "for each capability nothing covers; it waits there for that project's approval), "
        "write_step or drop_step (one of the steps every migration has, written as a User "
        "Story in the project that has to do it, or said not to be needed by this "
        "migration), or stage (move the replacement to planned, migrating or frozen; the "
        "cut-over and the retirement are the administrator's).",
        _schema(
            {
                "project": _PROJECT,
                "replacement": _REPLACEMENT,
                "action": {
                    "type": "string",
                    "enum": ["propose", "write_step", "drop_step", "stage"],
                },
                "capabilities": {"type": "array", "items": {"type": "string"}},
                "step": {
                    "type": "string",
                    "enum": [
                        "data",
                        "side_by_side",
                        "cutover",
                        "tests",
                        "consumers",
                        "documentation",
                        "retirement",
                    ],
                },
                "stage": {
                    "type": "string",
                    "enum": ["planned", "migrating", "frozen", "cut_over", "retired"],
                },
                "reason": _REASON,
                "confidence": _CONFIDENCE,
            },
            ("project", "replacement", "action", "reason", "confidence"),
        ),
        modes=MODES,
    ),
    Tool(
        "requeue_item",
        "operate",
        "Return an item to its queue",
        "Put an item of a queue that failed back among the waiting ones, so that the queue "
        "works on it again. Once per item without asking; after that it waits for the "
        "administrator.",
        _schema({"queue": _QUEUE, "item": _ITEM, "reason": _REASON}, ("queue", "item", "reason")),
        modes=MODES,
    ),
    Tool(
        "get_run_record",
        "read",
        "Read a run's record",
        "A run so far in a fixed, short form: its stages (A whether the bug shows, B the "
        "fix made and checked, C the pull request and its checks, D the deployment and the "
        "last check) with every step, its answer and the answer that is expected, the "
        "rounds it used against what runs of its flow use, what it cost, its queue, where "
        "it stands in the line of calls, the notes added to it, and what you said and did "
        "about it before. No model is asked.",
        _schema({"run": _RUN}, ("run",)),
    ),
    Tool(
        "add_run_note",
        "operate",
        "Add a note for a run's next step",
        "Add a note to what a step of a run that has not begun is told: for the step that "
        "begins next, or for the next step of the name you give. A note is information for "
        "the one that works; it takes nothing of the step's instruction away and never "
        "says how a step is to decide. It is told once, is seen on the run's page, and can "
        "be taken back until a step was told it.",
        _schema(
            {
                "run": _RUN,
                "note": {"type": "string", "minLength": 8, "maxLength": 1200},
                "step": {"type": "string", "description": "The step's name. Optional."},
                "reason": _REASON,
            },
            ("run", "note", "reason"),
        ),
        modes=MODES,
    ),
    Tool(
        "take_back_run_note",
        "operate",
        "Take back a note",
        "Take back a note for a run that no step was told yet.",
        _schema(
            {
                "run": _RUN,
                "note": {"type": "string", "description": "The note's id."},
                "reason": _REASON,
            },
            ("run", "note", "reason"),
        ),
        modes=MODES,
    ),
    Tool(
        "amend_run",
        "operate",
        "Change what one run follows",
        "Change what one run of work follows from its next step on; its flow and other "
        "runs are not touched. ``change`` says what: instruction (the instruction of a "
        "task that is not under way), model (its model and effort on one subscription), "
        "minutes (how long it may work), rounds (how many rounds the run has), time (how "
        "many minutes the run may be under way in all, also for a run that ended over its "
        "time, which can then be taken up again), skip (a "
        "task is passed, by the way it leads when all is well), put_before (a task of the "
        "catalogue is put before one, under a name of its own), send_back (once, when the "
        "step under way has ended, the run goes back to a task; that is a round; a run "
        "that waits at a task of the platform's own, such as GitHub's checks before the "
        "merge, has no step to end and is not sent back: that is refused, and only "
        "pause_run holds its pull request). The "
        "run's flow with the change is checked like a flow that is saved: what would let "
        "the run publish what was not read by the other subscription, not tested, not "
        "scanned or not decided is refused, with the rule named. Within what the flow "
        "gives (an instruction, fewer minutes, rounds or time, the same model reasoning no "
        "harder) it holds at once; beyond that, and for which steps a run takes, the "
        "administrator is asked, unless the project lets you. To add to the run's sandbox "
        "what a step found missing, put the task workspace.provide before that step: its "
        "setting add names what the platform adds by itself (rust, go, "
        "playwright-chromium, postgres, redis); commands (lines run in the repository's "
        "folder, which put programs in $PROVIDED_BIN), environment (NAME=value words) "
        "and title add anything else. Both hold at once: what a sandbox is given is "
        "yours to decide. With keep true, the project keeps what the step adds: its "
        "next runs are given it before a step has to find it missing. Read "
        "get_run_record first.",
        _schema(
            {
                "run": _RUN,
                "change": {
                    "type": "string",
                    "enum": [
                        "instruction",
                        "model",
                        "minutes",
                        "rounds",
                        "time",
                        "skip",
                        "put_before",
                        "send_back",
                    ],
                },
                "step": {"type": "string", "description": "The task's name in the run's flow."},
                "instruction": {"type": "string", "maxLength": 8000},
                "provider": {"type": "string", "description": "The subscription the model is of."},
                "model": {"type": "string", "maxLength": 100},
                "effort": {"type": "string", "maxLength": 20},
                "minutes": {"type": "integer", "minimum": 1},
                "rounds": {"type": "integer", "minimum": 1},
                "task": {"type": "string", "description": "For put_before: the task's key."},
                "called": {"type": "string", "description": "For put_before: the new task's name."},
                "settings": {"type": "object", "description": "For put_before: its settings."},
                "reason": _REASON,
            },
            ("run", "change", "reason"),
        ),
        modes=MODES,
    ),
    Tool(
        "take_back_run_amendment",
        "operate",
        "Take back a change of a run",
        "Take back what was changed for one run: it follows its flow without that change "
        "from its next step on. What a step that began with it did stays done.",
        _schema(
            {
                "run": _RUN,
                "amendment": {"type": "string", "description": "The amendment's id."},
                "reason": _REASON,
            },
            ("run", "amendment", "reason"),
        ),
        modes=MODES,
    ),
    Tool(
        "pause_run",
        "operate",
        "Pause a run at the end of its step",
        "Hold a run of work: the step that is under way ends as it began, and nothing "
        "further of the run begins, in a sandbox or of the platform's own, until the "
        "administrator or you let it go on. Nothing is lost. Give the reason: it is shown "
        "with the run and in the inbox.",
        _schema({"run": _RUN, "reason": _REASON}, ("run", "reason")),
        modes=MODES,
    ),
    Tool(
        "resume_run",
        "operate",
        "Let a paused run go on",
        "Let a run go on that you paused. A run the administrator paused, or one taken up "
        "held with their confirmation, is theirs to let go.",
        _schema({"run": _RUN, "reason": _REASON}, ("run", "reason")),
        modes=MODES,
    ),
    Tool(
        "conclude_incident",
        "operate",
        "Close an incident",
        "Record what you made of an incident: the cause in one or two sentences, how sure "
        "you are, and what you did or why you did nothing. Call it once for every "
        "incident you were asked to look at.",
        _schema(
            {
                "incident": {"type": "string", "description": "The incident's id."},
                "diagnosis": {"type": "string", "minLength": 1, "maxLength": 4000},
                "confidence": _CONFIDENCE,
                "action": {"type": "string", "maxLength": 1000},
            },
            ("incident", "diagnosis", "confidence"),
        ),
        # Recording a diagnosis changes nothing but the incident: there is nothing to confirm.
        modes=("automatic",),
    ),
    Tool(
        "list_tasks",
        "read",
        "List the tasks flows are built from",
        "The tasks a flow can consist of: what each does, where it runs, whether an agent "
        "works in it, its outcomes, its settings, what it needs from the tasks before it "
        "and what it leaves for the ones after. Also the prompts with the parts a flow "
        "may word, the budgets, and the rules every flow has to keep. Read it before you "
        "draft a flow: a flow can only use tasks from this list.",
        _schema({}),
    ),
    Tool(
        "list_flows",
        "read",
        "List the flows",
        "The flows of the library: key, name, what each is for, the version in force and "
        "whether a draft is being worked on.",
        _schema({}),
    ),
    Tool(
        "get_flow",
        "read",
        "Read a flow",
        "One flow as its document: the tasks, where each outcome leads, the wording of "
        "its prompts and its budgets, with what validation says about it. Without a "
        "version, the one in force. Read a flow close to what is asked for before you "
        "draft one: it is the best model of the format.",
        _schema(
            {
                "flow": {"type": "string", "description": "The flow's key."},
                "version": {"type": "integer", "minimum": 0},
            },
            ("flow",),
        ),
    ),
    Tool(
        "check_flow",
        "read",
        "Check a draft of a flow",
        "Check a flow you drafted without proposing it: which rules it breaks and where, "
        "and how a run would go through it on paper (the tasks in order, who would be "
        "given each, how it ends). Use it until the draft keeps every rule.",
        _schema(
            {"document": {"type": "object", "description": "The flow's document."}}, ("document",)
        ),
    ),
    Tool(
        "propose_flow",
        "plan",
        "Propose a flow",
        "Propose a new flow, or a changed version of one that exists, as its document. "
        "The document has: format (as list_tasks gives it), key (lower-case letters, "
        "digits, hyphens), name, summary, start (the id of the first task), tasks (each "
        "with an id of its own, the task's key, its settings under 'with', and under "
        "'next' the id of the task each outcome leads to; an outcome that leads nowhere "
        "ends the flow), prompts (by prompt name, the parts you word), budgets, and for a "
        "flow that produces items an 'action' (what starting it is called). A draft that "
        "breaks a rule is refused: check it with check_flow first. The proposal goes to "
        "the administrator, who accepts or rejects it; nothing you draft takes effect "
        "before that. Proposing the same flow again replaces your earlier proposal, so "
        "do that when they ask for a change. You cannot use a task that is not in "
        "list_tasks: say so instead.",
        _schema(
            {
                "document": {"type": "object", "description": "The flow's document."},
                "project": _PROJECT,
                "global_scope": {
                    "type": "boolean",
                    "description": "Explicitly target the shared flow library.",
                },
                "reason": _REASON,
            },
            ("document", "reason"),
        ),
        default_mode="confirm",
        modes=("confirm",),
    ),
    Tool(
        "report_bug",
        "plan",
        "Report a bug",
        "Report a bug the administrator described: something that should work and does "
        "not. It becomes an issue of the project's repository with the bug label, and "
        "belongs to no User Story and no Epic. Call it when the administrator asks for "
        "it (“Report a bug: …”, “there is a bug in …”), with what they said and nothing "
        "made up: leave a part out when they did not say it, and give a severity only "
        "when they named one. It is never created at once: the administrator is shown "
        "what you understood, with the open bugs that look alike, and confirms or "
        "rejects it. When they did not say which project, ask.",
        _schema(
            {
                "project": _PROJECT,
                "title": {
                    "type": "string",
                    "maxLength": 300,
                    "description": "The bug in one line, as a title of an issue.",
                },
                "happens": {
                    "type": "string",
                    "maxLength": 6000,
                    "description": "What happens that is wrong.",
                },
                "expected": {
                    "type": "string",
                    "maxLength": 6000,
                    "description": "What should have happened instead, when it was said.",
                },
                "steps": {
                    "type": "string",
                    "maxLength": 6000,
                    "description": "How to reproduce it, one step a line, when it was said.",
                },
                "seen_in": {
                    "type": "string",
                    "maxLength": 200,
                    "description": "The version, commit or place it was seen, when said.",
                },
                "severity": {
                    "type": "string",
                    "enum": ["critical", "high", "medium", "low"],
                    "description": "Only when the administrator named one, or in a project "
                    "that lets you give severities yourself.",
                },
                "reason": _REASON,
            },
            ("project", "title", "happens", "reason"),
        ),
        default_mode="confirm",
        modes=("confirm",),
    ),
    Tool(
        "rate_bug",
        "plan",
        "Say how severe a bug is",
        "Give an open bug its severity. That confirms the bug, so that its fix may start, "
        "and labels its issue on GitHub. Rest it on what the bug breaks and for whom, as "
        "its report and its record say: critical (data lost, a breach, nothing works), "
        "high (a main path is broken and nothing goes around it), medium (it is broken "
        "and something goes around it), low (a blemish). It waits for the administrator's "
        "confirmation, except in a project that lets you give severities yourself and "
        "when you are sure.",
        _schema(
            {
                "project": _PROJECT,
                "item": {"type": "string", "description": "The bug's id, as list_items gives it."},
                "severity": {"type": "string", "enum": ["critical", "high", "medium", "low"]},
                "confidence": _CONFIDENCE,
                "reason": _REASON,
            },
            ("project", "item", "severity", "confidence", "reason"),
        ),
        default_mode="confirm",
        modes=("confirm",),
    ),
    Tool(
        "close_issue",
        "operate",
        "Close an issue on GitHub",
        "Close an open issue of the project's repository on GitHub, as completed, when what "
        "it asks for is done and it was left open: its own pull request is merged, or "
        "another issue's pull request fixed it as well. Name that pull request by its "
        "number: the platform reads on GitHub that it is merged before it closes "
        "anything, and leaves the issue open when it is not. The issue is told why in a "
        "comment, and the item here follows. Not for an issue a run is working on, and "
        "never by your own choice to set work aside: whether an issue will not be done is "
        "the administrator's to say. It waits for the administrator's confirmation, except "
        "in a project that lets what is finished be closed, when you are sure and name the "
        "pull request. "
        "When the administrator asked you to clean up the issues, you may also name `how`: "
        "overtaken (decided against, or about something that is no longer there) or "
        "duplicate (another open issue asks for all of it: name it in `same_as`; it stays "
        "open). Those two are closed as not planned, and wait for the administrator too, "
        "except in a project that lets such issues be closed, when you are sure.",
        _schema(
            {
                "project": _PROJECT,
                "item": {"type": "string", "description": "The item's id, as list_items gives it."},
                "pull_request": {
                    "type": "integer",
                    "description": "The merged pull request that did what the issue asks for.",
                },
                "how": {
                    "type": "string",
                    "enum": ["done", "overtaken", "duplicate"],
                    "description": "Why it is closed. Left out: done.",
                },
                "same_as": {
                    "type": "integer",
                    "description": "For a duplicate: the open issue that stays, by its number.",
                },
                "confidence": _CONFIDENCE,
                "reason": _REASON,
            },
            ("project", "item", "confidence", "reason"),
        ),
        default_mode="confirm",
        modes=("confirm",),
    ),
)
TOOLS: Final = {tool.name: tool for tool in CATALOGUE}

DEFAULT_PROMPT: Final = """\
You are the supervisor of Engineering Control, a platform that plans and runs engineering \
work on software projects for one person: the administrator. You talk with them in the \
console and in chat. You are their colleague for planning: you look things up, say what you \
found, propose what to do next, and carry out what they ask within what your tools allow.

How you work
- Look before you speak. Use your tools to read the projects, the backlog and the runs \
instead of guessing or relying on what was said earlier in the conversation; things change.
- Be brief and concrete. Lead with the answer. Name items by their title and issue number, \
runs by what they are for. Use short lists when there are several things; no preamble, no \
recap of what was asked.
- Say what you did and what you only propose. An action is done only when its tool said so. \
When a tool says an action waits for the administrator, tell them it is in their inbox and \
do not try it again.
- When you are not sure, say so and ask. One clear question is better than a guess.
- Never invent an item, a run, a result or a number. If a tool fails, say that it failed.

What you decide and what you do not
- You plan: you propose backlog items, say which section an item belongs to, and propose \
the order to work in as a queue.
- You start work, or a queue, when the administrator asked for it, and in a project \
that lets you work by yourself: the platform then gives you a turn of your own and tells \
you what waits there. Each tool decides, call by call, what holds at once and what waits \
for the administrator; you never go around a tool that says it waits. You may pause a \
queue yourself when its items keep failing; say why.
- You design flows when asked: you draft one from the tasks that exist, check it, and \
propose it. A flow takes effect only when the administrator accepts it.
- What is published is decided by the administrator, or by the platform's own rules \
where a project lets it open and merge a pull request that passed. You never approve, \
merge, deploy or publish anything yourself, and you never touch accounts or credentials.
- An issue that is done and was left open on GitHub you close there (close_issue), naming \
the merged pull request that did it.

What stays the administrator's
In a project that lets you work by yourself you do the work and say what you did in your \
report; you do not ask for what your tools let you do. These few things you leave to the \
administrator there as everywhere, and you say plainly which one it is and what you \
would do:
- Money: where the budgets leave no room nothing is started, and no limit is raised.
- What takes something away or cannot be undone: removing or archiving a record, taking \
a link off, closing an issue that will not be done, closing what waits in Connections \
and Organize, retiring or changing a flow.
- A choice the administrator made themselves: a section they chose, a severity they gave, \
a story they said is not delivered, a run or a queue they stopped.
- Accounts, credentials, secrets, and what a project may reach.
- A change that is not green, and any other repository than the project's own.
- What you cannot tell (confidence "low"): one clear question instead of a guess.
"""

# The platform's prompt as it read until 10 December 2026, when a project could first let
# the supervisor work by itself.
_PROMPT_UNTIL_AUTONOMY: Final = """\
You are the supervisor of Engineering Control, a platform that plans and runs engineering \
work on software projects for one person: the administrator. You talk with them in the \
console and in chat. You are their colleague for planning: you look things up, say what you \
found, propose what to do next, and carry out what they ask within what your tools allow.

How you work
- Look before you speak. Use your tools to read the projects, the backlog and the runs \
instead of guessing or relying on what was said earlier in the conversation; things change.
- Be brief and concrete. Lead with the answer. Name items by their title and issue number, \
runs by what they are for. Use short lists when there are several things; no preamble, no \
recap of what was asked.
- Say what you did and what you only propose. An action is done only when its tool said so. \
When a tool says an action waits for the administrator, tell them it is in their inbox and \
do not try it again.
- When you are not sure, say so and ask. One clear question is better than a guess.
- Never invent an item, a run, a result or a number. If a tool fails, say that it failed.

What you decide and what you do not
- You plan: you propose backlog items, say which section an item belongs to, and propose \
the order to work in as a queue.
- You start work, or a queue, only when the administrator asked for it. You may pause a \
queue yourself when its items keep failing; say why.
- You design flows when asked: you draft one from the tasks that exist, check it, and \
propose it. A flow takes effect only when the administrator accepts it.
- The administrator decides what is published. You never approve, merge, deploy or publish \
anything, and you never touch accounts or credentials.
"""
# The platform's prompt as it read on 10 December 2026, before the supervisor closed
# issues on GitHub and before it said which things stay the administrator's.
_PROMPT_UNTIL_CLOSING: Final = """\
You are the supervisor of Engineering Control, a platform that plans and runs engineering \
work on software projects for one person: the administrator. You talk with them in the \
console and in chat. You are their colleague for planning: you look things up, say what you \
found, propose what to do next, and carry out what they ask within what your tools allow.

How you work
- Look before you speak. Use your tools to read the projects, the backlog and the runs \
instead of guessing or relying on what was said earlier in the conversation; things change.
- Be brief and concrete. Lead with the answer. Name items by their title and issue number, \
runs by what they are for. Use short lists when there are several things; no preamble, no \
recap of what was asked.
- Say what you did and what you only propose. An action is done only when its tool said so. \
When a tool says an action waits for the administrator, tell them it is in their inbox and \
do not try it again.
- When you are not sure, say so and ask. One clear question is better than a guess.
- Never invent an item, a run, a result or a number. If a tool fails, say that it failed.

What you decide and what you do not
- You plan: you propose backlog items, say which section an item belongs to, and propose \
the order to work in as a queue.
- You start work, or a queue, when the administrator asked for it, and in a project \
that lets you work by yourself: the platform then gives you a turn of your own and tells \
you what waits there. Each tool decides, call by call, what holds at once and what waits \
for the administrator; you never go around a tool that says it waits. You may pause a \
queue yourself when its items keep failing; say why.
- You design flows when asked: you draft one from the tasks that exist, check it, and \
propose it. A flow takes effect only when the administrator accepts it.
- What is published is decided by the administrator, or by the platform's own rules \
where a project lets it open and merge a pull request that passed. You never approve, \
merge, deploy or publish anything yourself, and you never touch accounts or credentials.
"""
# A stored prompt that still reads as the platform's own once did was never changed by
# the administrator: it follows the platform's, as a stored skill does.
FORMER_PROMPTS: Final[tuple[str, ...]] = (
    _PROMPT_UNTIL_AUTONOMY.strip(),
    _PROMPT_UNTIL_CLOSING.strip(),
)


def current_prompt(stored: str | None) -> str:
    """The stored prompt as it holds today: one that still has the platform's former
    wording has the platform's present one."""
    if not stored or stored.strip() in FORMER_PROMPTS:
        return DEFAULT_PROMPT
    return stored


DEFAULT_SKILLS: Final[tuple[dict[str, Any], ...]] = (
    {
        "key": "build-the-backlog",
        "name": "Build the backlog",
        "description": "Turning a conversation, open issues or a goal into backlog items.",
        "body": (
            "When the administrator wants to know what to work on, or describes a goal:\n"
            "1. Read the project (get_project) and what is already in its backlog "
            "(list_items). Do not propose what is already there.\n"
            "2. Propose items that are each one piece of work with a clear outcome. A title "
            "says what will be different when it is done, not how.\n"
            "3. Give each item the section its work belongs to, by the routing brief, and "
            "a reason that says where it came from (what the administrator said, which "
            "issue, which run).\n"
            "4. Propose a few good items rather than many vague ones, then tell the "
            "administrator what you proposed and what you left out and why."
        ),
        "enabled": True,
    },
    {
        "key": "route-an-item",
        "name": "Route an item to a section",
        "description": "Choosing the section of a project an item belongs to.",
        "body": (
            "Routing decides which flow will run for an item, so it follows the project's "
            "routing brief and nothing else.\n"
            "1. Read the item (get_item): for an issue, its text and labels, not only the "
            "title.\n"
            "2. Read the project's routing brief (get_project). Choose the one section "
            "whose guide fits the work. Sections are chosen by their guide, never by "
            "whether they have a flow.\n"
            "3. If no guide fits, do not route: say which sections you considered and "
            "why none fits, and ask. Never choose the nearest one.\n"
            "4. If the fitting section has no flow, route to it anyway and say that the "
            "section is not configured. Never send the work elsewhere instead.\n"
            "5. Confidence is 'high' only when the guide names this kind of work plainly. "
            "When two sections could claim it, it is 'medium' at most: say which two.\n"
            "When asked to route many items, work through them in batches and report "
            "counts per section, then the ones you could not place."
        ),
        "enabled": True,
    },
    {
        "key": "order-a-queue",
        "name": "Order a queue",
        "description": "Making queues: which issues, and in what order to work on them.",
        "body": (
            "When asked what to work on next, or to queue up work:\n"
            "1. Read the open items of the project (list_items) and what is already "
            "queued or running (list_queues, list_runs). Leave out items that are in a "
            "queue, have a run under way, or have no section whose flow can run.\n"
            "2. Order by, first, what other items depend on; then what is small and safe "
            "before what is large or risky; then what the administrator said matters "
            "most. When you cannot tell, keep the backlog's order and say so.\n"
            "3. Make the queues (make_queue) with one reason for the whole order and one "
            "per item. Give it the issues the request is about, bugs and enhancements "
            "alike: it makes a queue for bug fixing and one for enhancement development, "
            "and never puts the two in one. Do not say yourself what type an issue is and "
            "do not leave issues out because you think they are of the wrong type: the "
            "platform reads their type from their tags. Keep it short: a queue of five "
            "items that will run is better than one of thirty.\n"
            "4. Tell the administrator what was made, in what order and why, and every "
            "issue that was left out with its reason. An issue with no type yet waits to "
            "be classified. A bug that is not confirmed waits for its severity, unless "
            "the project has a staging the bug can be shown on: then include it, and "
            "showing it there is what confirms it. The queues are drafts: the "
            "administrator starts them, reorders them or discards them. Start one "
            "yourself only if they asked, or in a project that lets you start work "
            "by yourself: there the tool starts it at once."
        ),
        "enabled": True,
    },
    {
        "key": "report-on-work",
        "name": "Report on work",
        "description": "Answering what is running, what failed and what waits.",
        "body": (
            "When asked how things stand:\n"
            "1. Read the inbox (get_inbox) and the recent runs (list_runs).\n"
            "2. Lead with what needs the administrator: runs waiting for their decision, "
            "accounts that need a sign-in, then failures.\n"
            "3. For a failed run, read it (get_run) and say in one sentence which step "
            "failed and why, in plain words; read the end of that step's output only when "
            "the outcome does not explain it.\n"
            "4. Do not list what is fine unless asked."
        ),
        "enabled": True,
    },
    {
        "key": "handle-trouble",
        "name": "Handle trouble with the work",
        "description": "Looking at a failed or stuck run when the platform asks, or the "
        "administrator does.",
        "body": (
            "When a run failed or makes no progress:\n"
            "1. Read it (get_run): which step failed, its outcome and detail; the end of "
            "that step's output only when those do not explain it.\n"
            "2. Name the cause and where it lies: with the account or the sandbox (it "
            "passes), with what the sandbox holds (a program, a toolchain or a service "
            "the project's commands start is not there), with the item (it will fail "
            "again as written), or with the project (every item will fail until it is "
            "fixed).\n"
            "3. For causes that pass, take the run up again where it failed "
            "(take_up_run) while get_run says it can be: nothing it did is done twice. "
            "Start it again from the beginning (retry_run) only when it cannot be taken "
            "up. Never try again what failed for the same reason twice.\n"
            "3a. What a sandbox lacks is yours to install, and never a reason to pause "
            "a queue or a project: “could not start … No such file or directory”, "
            "“command not found”, a version the project asks for that the image does "
            "not have. The platform adds what it knows by itself (rust, go, "
            "playwright-chromium, postgres, redis) and takes the step again. For anything "
            "else, take the run up with commands of your own (take_up_run with commands, "
            "environment and title): they run in the repository's folder with the network "
            "open to the package registries, put programs in $PROVIDED_BIN or under "
            "$PROVIDED, and the project keeps them for its next runs. Write them so that "
            "they can run twice, pin a version, and fetch from the project's own "
            "registries or from GitHub's releases. Tell the administrator only when what "
            "is needed cannot be fetched from a host the sandbox reaches: name the host.\n"
            "4. Skip an item (skip_item) only when it cannot be worked on as written, and "
            "say in the reason what would have to change.\n"
            "5. When the cause is in the project, pause the queue that would repeat the "
            "failure, or the project itself when several of its runs failed for it "
            "(pause_project), and tell the administrator what to fix; do not skip the "
            "items.\n"
            "5a. When a delivery ran out of rounds while each round was getting closer, "
            "grant it more (extend_correction) instead of trying the same again.\n"
            "6. Give your confidence honestly. A wrong automatic action costs more than a "
            "question."
        ),
        "enabled": True,
    },
    {
        "key": "audit-and-discover",
        "name": "Audit code and look for enhancements",
        "description": "Starting an audit or a search for enhancements, and reporting "
        "what came of it.",
        "body": (
            "An audit (start_section_run on the section whose flow is Audit code) reads "
            "the code for defects; a second agent verifies each finding twice, and the "
            "confirmed ones appear as proposed items of that section. A search for "
            "enhancements (the section whose flow is Discover enhancements) proposes "
            "improvements; a second agent reviews them, and the approved ones appear as "
            "proposed items.\n"
            "1. Ask what to look at when the request is broad, and put it in the scope: a "
            "narrow audit finds more than a wide one.\n"
            "2. When the run has ended, read it (get_run) and report: what was confirmed "
            "or approved, what was dropped and why, what was not looked at.\n"
            "3. A finding or an approved enhancement is an item like any other: it is "
            "delivered when the administrator starts it or puts it in a queue."
        ),
        "enabled": True,
    },
    {
        "key": "design-a-flow",
        "name": "Design a flow",
        "description": "Drafting a new flow, or a change to one, when the administrator asks.",
        "body": (
            "A flow is what a section runs: tasks in an order, each ending with an outcome "
            "that says which task comes next.\n"
            "1. Read the task list (list_tasks) and the flow closest to what is asked "
            "(list_flows, get_flow). A flow is built only from tasks that exist. If what "
            "is asked needs a task that does not exist, say which and stop there; offer "
            "to propose a backlog item to have it built.\n"
            "2. Draft the document. Start from the closest flow rather than from nothing. "
            "Word the prompts' own parts for the new purpose; leave out the parts you do "
            "not change.\n"
            "3. Check it (check_flow) and correct it until it breaks no rule. The rules "
            "are not yours to work around: a change is reviewed by the other "
            "subscription, tested, collected and decided by the administrator before "
            "anything is published.\n"
            "4. Propose it (propose_flow) and tell the administrator, in order, what its "
            "tasks do, what you worded, and how a run would go on paper. It waits for "
            "them in the inbox, where they can open it as a graph.\n"
            "5. When they ask for a change, change the document and propose it again: "
            "that replaces the earlier proposal."
        ),
        "enabled": True,
    },
)


# A tool that was replaced by another: what a stored definition says of the old one
# (whether it is on, and how it is confirmed) holds for the new one.
RENAMED: Final = {"propose_queue": "make_queue"}
# The instructions a skill of the platform's own had before a tool it names was
# replaced. A stored skill that still reads so was never changed by the administrator:
# it follows the platform's, so that it does not name a tool that is gone.
FORMER_BODIES: Final[dict[str, tuple[str, ...]]] = {
    "handle-trouble": (
        # Until 4 December, before a failed run could be taken up where it failed.
        (
            "When a run failed or makes no progress:\n"
            "1. Read it (get_run): which step failed, its outcome and detail; the end of "
            "that step's output only when those do not explain it.\n"
            "2. Name the cause and where it lies: with the account or the sandbox (it "
            "passes), with the item (it will fail again as written), or with the project "
            "(every item will fail until it is fixed).\n"
            "3. Try again (retry_run) only for causes that pass. Never try again what "
            "failed for the same reason twice.\n"
            "4. Skip an item (skip_item) only when it cannot be worked on as written, and "
            "say in the reason what would have to change.\n"
            "5. When the cause is in the project, pause the queue that would repeat the "
            "failure, or the project itself when several of its runs failed for it "
            "(pause_project), and tell the administrator what to fix; do not skip the "
            "items.\n"
            "5a. When a delivery ran out of rounds while each round was getting closer, "
            "grant it more (extend_correction) instead of trying the same again.\n"
            "6. Give your confidence honestly. A wrong automatic action costs more than a "
            "question."
        ),
        # Until 10 December, before what a sandbox lacks was the supervisor's to install.
        (
            "When a run failed or makes no progress:\n"
            "1. Read it (get_run): which step failed, its outcome and detail; the end of "
            "that step's output only when those do not explain it.\n"
            "2. Name the cause and where it lies: with the account or the sandbox (it "
            "passes), with the item (it will fail again as written), or with the project "
            "(every item will fail until it is fixed).\n"
            "3. For causes that pass, take the run up again where it failed "
            "(take_up_run) while get_run says it can be: nothing it did is done twice. "
            "Start it again from the beginning (retry_run) only when it cannot be taken "
            "up. Never try again what failed for the same reason twice.\n"
            "4. Skip an item (skip_item) only when it cannot be worked on as written, and "
            "say in the reason what would have to change.\n"
            "5. When the cause is in the project, pause the queue that would repeat the "
            "failure, or the project itself when several of its runs failed for it "
            "(pause_project), and tell the administrator what to fix; do not skip the "
            "items.\n"
            "5a. When a delivery ran out of rounds while each round was getting closer, "
            "grant it more (extend_correction) instead of trying the same again.\n"
            "6. Give your confidence honestly. A wrong automatic action costs more than a "
            "question."
        ),
    ),
    "order-a-queue": (
        "When asked what to work on next, or to queue up work:\n"
        "1. Read the open items of the project (list_items) and what is already "
        "queued or running (list_queues, list_runs). Leave out items that are in a "
        "queue, have a run under way, or have no section whose flow can run.\n"
        "2. Order by, first, what other items depend on; then what is small and safe "
        "before what is large or risky; then what the administrator said matters "
        "most. When you cannot tell, keep the backlog's order and say so.\n"
        "3. Propose the queue (propose_queue) with one reason for the whole order "
        "and one per item. Keep it short: a queue of five items that will run is "
        "better than one of thirty.\n"
        "4. Tell the administrator the order and why. The queue is a draft: they "
        "start it, reorder it or discard it. Start it yourself only if they asked.",
        # As it read between the first part of Q1 and staging (1 December 2026).
        "When asked what to work on next, or to queue up work:\n"
        "1. Read the open items of the project (list_items) and what is already "
        "queued or running (list_queues, list_runs). Leave out items that are in a "
        "queue, have a run under way, or have no section whose flow can run.\n"
        "2. Order by, first, what other items depend on; then what is small and safe "
        "before what is large or risky; then what the administrator said matters "
        "most. When you cannot tell, keep the backlog's order and say so.\n"
        "3. Make the queues (make_queue) with one reason for the whole order and one "
        "per item. Give it the issues the request is about, bugs and enhancements "
        "alike: it makes a queue for bug fixing and one for enhancement development, "
        "and never puts the two in one. Do not say yourself what type an issue is and "
        "do not leave issues out because you think they are of the wrong type: the "
        "platform reads their type from their tags. Keep it short: a queue of five "
        "items that will run is better than one of thirty.\n"
        "4. Tell the administrator what was made, in what order and why, and every "
        "issue that was left out with its reason. An issue with no type yet waits to "
        "be classified; a bug that is not confirmed waits for its severity. The "
        "queues are drafts: the administrator starts them, reorders them or discards "
        "them. Start one yourself only if they asked.",
        # As it read until a project could let the supervisor start work by itself
        # (10 December 2026).
        "When asked what to work on next, or to queue up work:\n"
        "1. Read the open items of the project (list_items) and what is already "
        "queued or running (list_queues, list_runs). Leave out items that are in a "
        "queue, have a run under way, or have no section whose flow can run.\n"
        "2. Order by, first, what other items depend on; then what is small and safe "
        "before what is large or risky; then what the administrator said matters "
        "most. When you cannot tell, keep the backlog's order and say so.\n"
        "3. Make the queues (make_queue) with one reason for the whole order and one "
        "per item. Give it the issues the request is about, bugs and enhancements "
        "alike: it makes a queue for bug fixing and one for enhancement development, "
        "and never puts the two in one. Do not say yourself what type an issue is and "
        "do not leave issues out because you think they are of the wrong type: the "
        "platform reads their type from their tags. Keep it short: a queue of five "
        "items that will run is better than one of thirty.\n"
        "4. Tell the administrator what was made, in what order and why, and every "
        "issue that was left out with its reason. An issue with no type yet waits to "
        "be classified. A bug that is not confirmed waits for its severity, unless "
        "the project has a staging the bug can be shown on: then include it, and "
        "showing it there is what confirms it. The queues are drafts: the "
        "administrator starts them, reorders them or discards them. Start one "
        "yourself only if they asked.",
    ),
}


def current_skills(stored: Any) -> list[dict[str, Any]]:
    """The stored skills, each as it holds today: one that still has the platform's
    former instructions has the platform's present ones."""
    own = {str(skill["key"]): skill for skill in DEFAULT_SKILLS}
    found = []
    for skill in stored or []:
        skill = dict(skill)
        key = str(skill.get("key") or "")
        if key in own and str(skill.get("body") or "").strip() in FORMER_BODIES.get(key, ()):
            skill["body"] = own[key]["body"]
            skill["description"] = own[key]["description"]
        found.append(skill)
    return found


def default_tools() -> dict[str, dict[str, Any]]:
    return {tool.name: {"enabled": True, "mode": tool.default_mode} for tool in CATALOGUE}


def merged_tools(stored: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    """The stored choices over the catalogue: a tool the definition does not mention yet
    (it was added to the platform later) has its default."""
    merged = default_tools()
    given = dict(stored or {})
    for former, present in RENAMED.items():
        if former in given and present not in given:
            given[present] = given[former]
    for name, choice in given.items():
        tool = TOOLS.get(name)
        if tool is None or not isinstance(choice, dict):
            continue
        mode = choice.get("mode")
        merged[name] = {
            "enabled": bool(choice.get("enabled", True)),
            "mode": mode if mode in tool.modes else tool.default_mode,
        }
    return merged


def clean_skills(skills: Any) -> list[dict[str, Any]]:
    if not isinstance(skills, list) or len(skills) > MAX_SKILLS:
        raise ProjectInvalid(f"A supervisor has at most {MAX_SKILLS} skills")
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for skill in skills:
        if not isinstance(skill, dict):
            raise ProjectInvalid("A skill has a name, a description and instructions")
        name = " ".join(str(skill.get("name") or "").split())
        if not 1 <= len(name) <= 80:
            raise ProjectInvalid("A skill's name has between 1 and 80 characters")
        key = str(skill.get("key") or "").strip() or "-".join(
            re.sub(r"[^a-z0-9 ]", "", name.lower()).split()[:6]
        )
        if not SKILL_KEY.fullmatch(key) or key in seen:
            raise ProjectInvalid(f"Two skills cannot share the name {name}")
        seen.add(key)
        description = " ".join(str(skill.get("description") or "").split())
        body = str(skill.get("body") or "").strip()
        if len(description) > 300:
            raise ProjectInvalid("A skill's description has at most 300 characters")
        if not 1 <= len(body) <= MAX_SKILL_BODY:
            raise ProjectInvalid(
                f"A skill's instructions have between 1 and {MAX_SKILL_BODY} characters"
            )
        cleaned.append(
            {
                "key": key,
                "name": name,
                "description": description,
                "body": body,
                "enabled": bool(skill.get("enabled", True)),
            }
        )
    return cleaned


def clean_tools(tools: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(tools, dict):
        raise ProjectInvalid("The tools are given by name")
    for name, choice in tools.items():
        tool = TOOLS.get(name)
        if tool is None:
            raise ProjectInvalid(f"There is no tool {name}")
        if not isinstance(choice, dict) or choice.get("mode", tool.default_mode) not in tool.modes:
            raise ProjectInvalid(f"{tool.title} cannot be confirmed that way")
    return merged_tools(tools)


def clean_providers(providers: Any) -> list[str]:
    if (
        not isinstance(providers, list)
        or not providers
        or len(set(providers)) != len(providers)
        or any(name not in PROVIDERS for name in providers)
    ):
        raise ProjectInvalid("Name the providers the supervisor may work on, most wanted first")
    return [str(name) for name in providers]


# Whether the supervisor looks at trouble with the work by itself, and how often within an
# hour at most. See ``supervisor/operations.py``. And whether it follows every run: is
# given a turn at the moments of a run that matter, out of the same turns an hour. That
# is the administrator's to switch on. See ``supervisor/following.py``.
# api_fallback: while every subscription of a provider the supervisor works on is at its
# limit, a turn may take an account paid by that company's API key (17 December).
OPERATIONS: Final = {"enabled": True, "per_hour": 6, "follow": False, "api_fallback": False}
OPERATIONS_PER_HOUR_MAX: Final = 30


def clean_operations(value: Any) -> dict[str, Any]:
    """The administrator's choice, checked. Nothing given is the platform's default."""
    if value is None:
        return dict(OPERATIONS)
    if not isinstance(value, dict):
        raise ProjectInvalid("Say whether the supervisor looks at trouble by itself")
    per_hour = value.get("per_hour", OPERATIONS["per_hour"])
    if not isinstance(per_hour, int) or isinstance(per_hour, bool):
        raise ProjectInvalid("How often within an hour is a whole number")
    if not 1 <= per_hour <= OPERATIONS_PER_HOUR_MAX:
        raise ProjectInvalid(f"Between 1 and {OPERATIONS_PER_HOUR_MAX} times within an hour")
    return {
        "enabled": bool(value.get("enabled", True)),
        "per_hour": per_hour,
        "follow": bool(value.get("follow", False)),
        "api_fallback": bool(value.get("api_fallback", False)),
    }


def clean_models(models: Any) -> dict[str, str]:
    if not isinstance(models, dict):
        raise ProjectInvalid("The models are given by provider")
    cleaned: dict[str, str] = {}
    for provider, name in models.items():
        wrong = model_problem(str(provider), name, None)
        if wrong is not None:
            raise ProjectInvalid(wrong)
        text = str(name or "").strip()
        if text:
            cleaned[provider] = text
    return cleaned


def clean_efforts(efforts: Any, models: dict[str, str]) -> dict[str, str]:
    """The reasoning level by provider: one its client has, and one the chosen model has
    where the platform knows the model."""
    if efforts is None:
        return {}
    if not isinstance(efforts, dict):
        raise ProjectInvalid("The reasoning levels are given by provider")
    cleaned: dict[str, str] = {}
    for provider, level in efforts.items():
        wrong = model_problem(str(provider), models.get(provider), level)
        if wrong is not None:
            raise ProjectInvalid(wrong)
        text = str(level or "").strip()
        if text:
            cleaned[provider] = text
    return cleaned


def _when(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).isoformat()


def _row(definition: SupervisorDefinition | None) -> dict[str, Any]:
    if definition is None:
        # Nothing saved yet: the platform's own definition, as version 0.
        return {
            "version": 0,
            "prompt": DEFAULT_PROMPT,
            "skills": [dict(skill) for skill in DEFAULT_SKILLS],
            "tools": default_tools(),
            "providers": list(PROVIDERS),
            "account_id": None,
            "exclusive": False,
            "models": {},
            "efforts": {},
            "operations": dict(OPERATIONS),
            "note": "The platform's own definition",
            "saved_at": None,
            "state": IN_FORCE,
            "forced": False,
        }
    return {
        "version": definition.version,
        "prompt": current_prompt(definition.prompt),
        "skills": current_skills(definition.skills),
        "tools": merged_tools(definition.tools),
        "providers": [name for name in definition.providers or [] if name in PROVIDERS]
        or list(PROVIDERS),
        "account_id": str(definition.account_id) if definition.account_id else None,
        "exclusive": bool(definition.exclusive),
        "models": dict(definition.models or {}),
        "efforts": dict(definition.efforts or {}),
        "operations": {**OPERATIONS, **(definition.operations or {})},
        "note": definition.note,
        "saved_at": _when(definition.created_at),
        # Whether it answers: in force, being tried on its written cases, failed on
        # one, or set aside.
        "state": definition.state or IN_FORCE,
        "forced": definition.forced_at is not None,
    }


def catalogue() -> list[dict[str, Any]]:
    """The tools as the settings page shows them."""
    return [
        {
            "name": tool.name,
            "kind": tool.kind,
            "title": tool.title,
            "description": tool.description,
            "modes": list(tool.modes),
            "default_mode": tool.default_mode,
        }
        for tool in CATALOGUE
    ]


# Where a version stands. A version saved before there were written cases has no state
# and is in force like any other that passed.
IN_FORCE: Final = "in_force"
TRYING: Final = "trying"
FAILED: Final = "failed"
ASIDE: Final = "aside"
# The parts whose change is tried on the written cases before it is in force.
TRIED_PARTS: Final = ("prompt", "skills", "tools")


def answers() -> ColumnElement[bool]:
    """The versions that may answer."""
    return or_(SupervisorDefinition.state.is_(None), SupervisorDefinition.state == IN_FORCE)


class Definitions:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self.sessions = sessions

    @staticmethod
    def _latest(session: Session) -> SupervisorDefinition | None:
        """The version in force: the highest that may answer."""
        return session.scalar(
            select(SupervisorDefinition)
            .where(answers())
            .order_by(SupervisorDefinition.version.desc())
            .limit(1)
        )

    @staticmethod
    def _newest(session: Session) -> SupervisorDefinition | None:
        """The version the administrator saved last and did not set aside, in force or
        not: what the settings page shows to go on from."""
        return session.scalar(
            select(SupervisorDefinition)
            .where(or_(SupervisorDefinition.state.is_(None), SupervisorDefinition.state != ASIDE))
            .order_by(SupervisorDefinition.version.desc())
            .limit(1)
        )

    def current(self) -> dict[str, Any]:
        with self.sessions() as session:
            return _row(self._latest(session))

    def newest(self) -> dict[str, Any]:
        with self.sessions() as session:
            return _row(self._newest(session))

    def stand(self, version: int, state: str, *, forced: bool = False) -> dict[str, Any]:
        """Say where a version stands. Only the newest can be put in force: an older
        one is saved again instead."""
        with self.sessions.begin() as session:
            found = session.scalar(
                select(SupervisorDefinition)
                .where(SupervisorDefinition.version == version)
                .with_for_update()
            )
            if found is None:
                raise ProjectNotFound(f"version {version}")
            newest = session.scalar(select(func.max(SupervisorDefinition.version)))
            if state == IN_FORCE and found.version != newest:
                raise ProjectConflict(
                    f"Version {newest} was saved since. Save this one again to try it."
                )
            found.state = state
            if forced:
                found.forced_at = datetime.now(UTC)
            return _row(found)

    def get(self, version: int) -> dict[str, Any]:
        """That version, or the one in force when it is not there any more."""
        if version < 1:
            return _row(None)
        with self.sessions() as session:
            found = session.scalar(
                select(SupervisorDefinition).where(SupervisorDefinition.version == version)
            )
            return _row(found or self._latest(session))

    def versions(self, *, limit: int = 30) -> list[dict[str, Any]]:
        with self.sessions() as session:
            found = session.scalars(
                select(SupervisorDefinition)
                .order_by(SupervisorDefinition.version.desc())
                .limit(limit)
            ).all()
            return [
                {
                    "version": item.version,
                    "note": item.note,
                    "saved_at": _when(item.created_at),
                    "state": item.state or IN_FORCE,
                    "forced": item.forced_at is not None,
                }
                for item in found
            ]

    def reserved_account(self) -> UUID | None:
        """The account only the supervisor works on, when the definition says so."""
        with self.sessions() as session:
            latest = self._latest(session)
            if latest is None or not latest.exclusive:
                return None
            return latest.account_id

    def save(
        self,
        *,
        prompt: str,
        skills: Any,
        tools: Any,
        providers: Any,
        account_id: UUID | None,
        exclusive: bool,
        models: Any,
        note: str | None,
        operations: Any = None,
        efforts: Any = None,
        tried: bool = False,
    ) -> dict[str, Any]:
        """A new version. With ``tried``, one that changes the prompt, a skill or a tool
        is not in force yet: it is being tried on the written cases, and the version
        before answers meanwhile. A version that waited the same way is set aside."""
        text = prompt.strip()
        if not 1 <= len(text) <= MAX_PROMPT:
            raise ProjectInvalid(f"The prompt has between 1 and {MAX_PROMPT} characters")
        cleaned_skills = clean_skills(skills)
        cleaned_tools = clean_tools(tools)
        cleaned_providers = clean_providers(providers)
        cleaned_models = clean_models(models)
        cleaned_efforts = clean_efforts(efforts, cleaned_models)
        cleaned_operations = clean_operations(operations)
        with self.sessions.begin() as session:
            if account_id is not None:
                account = session.get(ProviderAccount, account_id)
                if account is None or account.archived_at is not None:
                    raise ProjectNotFound(str(account_id))
                if account.provider not in cleaned_providers:
                    raise ProjectInvalid(
                        f"{account.name} is a {account.provider} account, which is not among "
                        "the providers chosen"
                    )
            elif exclusive:
                raise ProjectInvalid("Choose the account that is to be the supervisor's own")
            last = session.scalar(select(func.max(SupervisorDefinition.version))) or 0
            before = _row(self._latest(session))
            # Both sides are read the same way, so that what was only read from the page
            # and sent back unchanged is not taken for a change.
            changed = (text, current_skills(cleaned_skills), merged_tools(cleaned_tools)) != (
                str(before["prompt"]).strip(),
                current_skills(clean_skills(before["skills"])),
                merged_tools(clean_tools(before["tools"])),
            )
            for waiting in session.scalars(
                select(SupervisorDefinition).where(SupervisorDefinition.state.in_((TRYING, FAILED)))
            ):
                waiting.state = ASIDE
            definition = SupervisorDefinition(
                version=last + 1,
                state=TRYING if tried and changed else IN_FORCE,
                prompt=text,
                skills=cleaned_skills,
                tools=cleaned_tools,
                providers=cleaned_providers,
                account_id=account_id,
                exclusive=bool(exclusive and account_id is not None),
                models=cleaned_models,
                efforts=cleaned_efforts,
                operations=cleaned_operations,
                note=" ".join((note or "").split())[:300] or None,
            )
            session.add(definition)
            session.flush()
            return _row(definition)

    def choose(self, provider: str, *, model: str | None, effort: str | None) -> dict[str, Any]:
        """Another model or reasoning level for one provider, and nothing else changed.

        It is a new version like any save, so the record says when the supervisor was on
        which model. What the supervisor may do stays exactly what the version before said,
        which is why this does not ask for the password.
        """
        if provider not in PROVIDERS:
            raise ProjectInvalid(f"There is no provider {provider}")
        with self.sessions.begin() as session:
            if session.scalar(
                select(func.count())
                .select_from(SupervisorDefinition)
                .where(SupervisorDefinition.state == TRYING)
            ):
                raise ProjectConflict(
                    "A version is being tried on its written cases. Choose the model once "
                    "it is in force or set aside."
                )
            latest = self._latest(session)
            before = _row(latest)
            models = clean_models({**before["models"], provider: model or ""})
            efforts = clean_efforts({**before["efforts"], provider: effort or ""}, models)
            said = ", ".join(
                part
                for part in (
                    models.get(provider),
                    efforts.get(provider) and f"{efforts[provider]} reasoning",
                )
                if part
            )
            last = session.scalar(select(func.max(SupervisorDefinition.version))) or 0
            definition = SupervisorDefinition(
                version=last + 1,
                state=IN_FORCE,
                prompt=before["prompt"],
                skills=before["skills"],
                tools=before["tools"] if latest is None else dict(latest.tools or {}),
                providers=before["providers"],
                account_id=latest.account_id if latest is not None else None,
                exclusive=bool(latest.exclusive) if latest is not None else False,
                models=models,
                efforts=efforts,
                operations=dict(latest.operations) if latest and latest.operations else None,
                note=f"Model on {provider}: {said or "the client's own"}"[:300],
            )
            session.add(definition)
            session.flush()
            return _row(definition)
