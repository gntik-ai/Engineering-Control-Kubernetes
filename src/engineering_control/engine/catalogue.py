"""The catalogue of tasks: what a flow can be built from.

A task is code with a typed face. Its face says what a flow's author and the engine need
to know without reading the code: where it runs, whether an agent of a subscription works
in it, whether it can change the checkout or reach GitHub, what it needs from the tasks
before it and what it leaves for the ones after, which outcomes a flow can route on, and
how it can be set. The engine's safety rules (``validate``) are stated in these terms, so
they hold for every flow, whoever wrote it.

Credentials belong to task types, never to flows: an agent's task has an account's sign-in
and nothing else; only the platform's own tasks reach GitHub, and no sandbox holds a token
that can write.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Final

from engineering_control.engine import reviews
from engineering_control.engine.conditions import LEGACY
from engineering_control.github_app import MERGE_METHODS
from engineering_control.models.providers import API_KEYS, MODEL_NAME
from engineering_control.sandbox.deliver import BRANCH, MAX_ROUNDS, PROVIDERS, ROUNDS_CEILING

# The most a run may be granted, whatever its flow says.
MINUTES_CEILING: Final = 24 * 60
MINUTES_DEFAULT: Final = 8 * 60
TOKENS_CEILING: Final = 500_000_000
DOLLARS_CEILING: Final = 1000
AGENT_MINUTES: Final = 50
# How many commits the clone reads the names of changed files of.
HISTORY_COMMITS: Final = 300
AGENT_MINUTES_CEILING: Final = 55
AREAS_CEILING: Final = 6
FINDINGS_CEILING: Final = 8
PROPOSALS_CEILING: Final = 5
VERIFY_ROUNDS_CEILING: Final = 3
# How long GitHub's checks on a pull request are waited for: usually, and at most.
CHECKS_MINUTES: Final = 30
CHECKS_MINUTES_CEILING: Final = 180
# How long a merge may take to run on staging before the run says that it does not.
DEPLOY_MINUTES: Final = 60
DEPLOY_MINUTES_CEILING: Final = 240
# How often a run repairs what GitHub's checks failed on its pull request: usually, and
# at most.
REPAIR_ROUNDS: Final = 3
REPAIR_ROUNDS_CEILING: Final = 5
# How often a run brings its pull request up to date with the branch it is for, where
# the two conflict: usually, and at most.
UPDATE_ROUNDS: Final = 3
UPDATE_ROUNDS_CEILING: Final = 5


def updates_made(data: dict[str, Any]) -> int:
    """How often a run brought its pull request up to date because the two conflicted. The
    one made for a failed check was no conflict, and is not counted as one."""
    updates = [entry for entry in data.get("updates") or [] if isinstance(entry, dict)]
    return sum(1 for entry in updates if entry.get("for") != "checks")


# What an item a flow produces can be, for the backlog to show and to sort by.
ITEM_KINDS: Final = ("finding", "clean-up", "ui-finding", "ux-finding")
# The tasks that report candidate findings, and the tasks that verify them.
AUDITING: Final = ("agent.audit", "agent.audit_application")
VERIFYING: Final = ("agent.verify", "agent.verify_application")
REVIEW_TASKS: Final = (
    *AUDITING,
    *VERIFYING,
    "agent.review",
    "agent.review_proposals",
    "fix.review",
)


@dataclass(frozen=True)
class Param:
    """One setting of a task."""

    name: str
    # "bool", "int", "providers", "task", "choice", "models", "condition", "text" (long, has
    # to be written), "line" (short, may be empty), "commands" (a list of command lines)
    # or "agent" (one of the administrator's agents, by its id; empty for none).
    kind: str
    default: Any
    doc: str
    low: int | None = None
    high: int | None = None
    choices: tuple[str, ...] = ()
    # For a line: what it has to look like, and how that is said.
    pattern: str | None = None
    shape: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind,
            "default": self.default,
            "doc": self.doc,
            "low": self.low,
            "high": self.high,
            "choices": list(self.choices),
        }


@dataclass(frozen=True)
class TaskType:
    key: str
    group: str
    title: str
    summary: str
    # "sandbox": a pod runs it. "bench": the sandbox the run keeps carries it out, in
    # well under a second. "model": the platform asks a model over a provider's API,
    # without a sandbox, and the task is a step of the run like a sandbox's. "platform":
    # the platform performs it itself, with its own credentials, after the steps.
    # "control": it only decides where the flow goes on.
    # "part": it stands for the tasks of another flow, which run in its place.
    where: str
    account: bool = False  # an agent of a subscription works in it
    writes: bool = False  # it may change the checkout
    publishes: bool = False  # it reaches GitHub
    gate: bool = False  # it is part of what every change passes before it is published
    # The outcomes that say a change passed here: the review of the other subscription,
    # the tests, the scan for secrets. A change is published only by way of them.
    reviewed: tuple[str, ...] = ()
    tested: tuple[str, ...] = ()
    scanned: tuple[str, ...] = ()
    # The outcomes that say GitHub's own checks passed the pull request, and whether the
    # task merges one: a pull request is merged only by way of the first.
    checked: tuple[str, ...] = ()
    merges: bool = False
    # It adds to the pull request the run opened: what it publishes has to be reviewed,
    # tested, scanned and collected as any change, and is covered by the decision that
    # opened the pull request.
    adds: bool = False
    # It merges the branch the run's pull request is for into the checkout, without an
    # agent: what is published after it is tested, scanned and collected again, and its
    # pull request checked again. Where files conflict, what it leaves is not a change
    # anyone has read.
    updates: bool = False
    # The platform carries it out and tasks in a sandbox may follow it: the run goes on
    # in a sandbox from there.
    returns: bool = False
    # A loop goes round it: coming back to it is the loop's next step, not a round.
    loops: bool = False
    approval: bool = False  # the administrator decides here
    # It reads for the subscription that writes in the run: the maker's plan of a fix.
    with_writer: bool = False
    application: bool = False  # it looks at the project's running application in a browser
    # It looks at the project's staging where the project has one: unlike ``application``
    # it does not keep a flow from starting for a project that has none.
    staging: bool = False
    needs: tuple[str, ...] = ()
    produces: tuple[str, ...] = ()
    outcomes: tuple[str, ...] = ("ok",)
    params: tuple[Param, ...] = ()
    prompt: str | None = None
    # For a kind that is kept only for the flows that have it: what took its place.
    retired: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "group": self.group,
            "title": self.title,
            "summary": self.summary,
            "where": self.where,
            "account": self.account,
            "writes": self.writes,
            "publishes": self.publishes,
            "gate": self.gate,
            "passes": {
                "reviewed": list(self.reviewed),
                "tested": list(self.tested),
                "scanned": list(self.scanned),
                "checked": list(self.checked),
            },
            "merges": self.merges,
            "adds": self.adds,
            "updates": self.updates,
            "returns": self.returns,
            "loops": self.loops,
            "approval": self.approval,
            "application": self.application,
            "staging": self.staging,
            "needs": list(self.needs),
            "produces": list(self.produces),
            "outcomes": list(self.outcomes),
            "params": [param.as_dict() for param in self.params],
            "prompt": self.prompt,
            "retired": self.retired,
        }

    def defaults(self) -> dict[str, Any]:
        return {param.name: param.default for param in self.params}


_PROVIDERS: Final = Param(
    "providers",
    "providers",
    list(PROVIDERS),
    "The subscriptions the agent may work on, the most wanted first.",
)
_MODELS: Final = Param(
    "models",
    "models",
    {},
    "The model the agent works with on each subscription it may run on, and how hard it "
    "reasons. Nothing chosen leaves both to the subscription's client.",
)
_MINUTES: Final = Param(
    "minutes",
    "int",
    AGENT_MINUTES,
    "How long the agent may work before it is stopped.",
    low=5,
    high=AGENT_MINUTES_CEILING,
)
INSTRUCTION_CHARACTERS: Final = 8_000
_INSTRUCTION: Final = Param(
    "instruction",
    "text",
    "",
    "What the agent is to do, in your words. It is given to the agent as its task, "
    "between the platform's own rules, which it cannot change.",
    high=INSTRUCTION_CHARACTERS,
)
# How often a loop may ask its model for the next step: usually, and at most.
LOOP_STEPS: Final = 40
LOOP_STEPS_CEILING: Final = 200
# The ways a model that chooses the next step can go. Each leads where the flow says; a
# way that leads nowhere is not offered, except done, which then ends the run.
WAYS: Final = ("done", "search", "read", "edit", "check", "other")
# How many files Find the files hands on at most.
FOUND_CEILING: Final = 80
# What a task that asks a model over an API is set with.
ASK_TOKENS: Final = 8000
# How long a question asked in a batch is waited for, and at most.
BATCH_HOURS: Final = 24
ASK_TOKENS_CEILING: Final = 32000
# How often an answer of the wrong shape is asked for again.
ASK_AGAIN: Final = 3
ASK_MINUTES: Final = 5
ASK_MINUTES_CEILING: Final = 30
ASK_EFFORTS: Final = ("default", "low", "medium", "high", "xhigh", "max")
_NAME_OF_A_MODEL: Final = "the name of a model as its provider writes it, without spaces"
_ROUTING = (
    Param(
        "upstreams",
        "line",
        "",
        "Allowed OpenRouter upstream IDs, comma-separated. Leave empty for provider routing.",
        high=500,
    ),
    Param(
        "allow_fallbacks",
        "bool",
        True,
        "Allow another eligible OpenRouter upstream if the first is unavailable.",
    ),
)
_ASKED: Final = (
    *_ROUTING,
    Param(
        "instruction",
        "text",
        "",
        "What the model is asked, in your words. It is given to the model between the "
        "platform's own rules, which it cannot change.",
        high=INSTRUCTION_CHARACTERS,
    ),
    Param(
        "provider",
        "choice",
        API_KEYS[0],
        "The provider whose API the model is asked at. An account of that provider with "
        "a key has to be there.",
        choices=API_KEYS,
    ),
    Param(
        "model",
        "line",
        "",
        "The model, as the provider names it.",
        high=100,
        pattern=MODEL_NAME.pattern,
        shape=_NAME_OF_A_MODEL,
    ),
    Param(
        "then_provider",
        "choice",
        "none",
        "A second provider, asked when no account of the first can answer.",
        choices=("none", *API_KEYS),
    ),
    Param(
        "then_model",
        "line",
        "",
        "The model at the second provider.",
        high=100,
        pattern=MODEL_NAME.pattern,
        shape=_NAME_OF_A_MODEL,
    ),
    Param(
        "effort",
        "choice",
        "default",
        "How hard the model reasons, where the provider lets that be said (Anthropic, "
        "OpenAI). Default leaves it to the model.",
        choices=ASK_EFFORTS,
    ),
    Param(
        "with_change",
        "bool",
        True,
        "Give the model the change the run has collected, file by file, when there is one.",
    ),
    Param(
        "with_files",
        "bool",
        True,
        "Give the model the files Read the files read last, when a task before it read any.",
    ),
    Param(
        "cache",
        "choice",
        "automatic",
        "Whether the provider keeps the beginning of what the model is given, to read it "
        "again at a part of the price when another question of the run begins the same "
        "way. Most providers do it by themselves and are not asked. Anthropic does it "
        "where it is asked, and charges more for what it keeps than for what it only "
        "reads: automatic asks it in a loop and in a flow that asks a model more than "
        "once, for a few minutes; hour keeps it for an hour, at a higher price, for "
        "flows whose questions are far apart; off never asks.",
        choices=("automatic", "off", "hour"),
    ),
    Param(
        "asked",
        "choice",
        "at_once",
        "How the model is asked: at once, or in a batch. A batch is answered within "
        "hours, most within one, at about half the price, where the provider takes "
        "batches. The run waits for it and goes on when the answer is there.",
        choices=("at_once", "batch"),
    ),
    Param(
        "hours",
        "int",
        BATCH_HOURS,
        "For a question asked in a batch: how many hours its answer is waited for.",
        low=1,
        high=BATCH_HOURS,
    ),
    Param(
        "late",
        "choice",
        "stop",
        "For a question asked in a batch: what happens when its answer has not come in "
        "its time. Stop: the run fails and says so, and what was not answered is not "
        "charged. Ask: the question is asked at once, at the full price.",
        choices=("stop", "ask"),
    ),
    Param(
        "tokens",
        "int",
        ASK_TOKENS,
        "The longest answer the model may give, in tokens. A model that reasons before "
        "it answers is given as much again for its reasoning, and 16,000 tokens at the "
        "least, where its listing at OpenRouter says that it reasons: the provider "
        "counts the reasoning as part of the answer.",
        low=500,
        high=ASK_TOKENS_CEILING,
    ),
    Param(
        "again",
        "int",
        ASK_AGAIN,
        "How often an answer that does not have the asked shape is asked for again, "
        "each time told what was wrong with the answers before. Each asking is paid.",
        low=0,
        high=ASK_AGAIN,
    ),
    Param(
        "shape",
        "choice",
        "automatic",
        "How the model is kept to the shape of its answer. The platform checks every "
        "answer either way. Automatic: the provider is given the shape and holds the "
        "model to it, except in a loop and in a flow that asks a model more than once, "
        "where the shape is only said at the end of the question, so that the questions "
        "share what the provider kept. Held: the provider is always given the shape; at "
        "OpenRouter only an upstream that holds a model to a shape is then asked. "
        "Choose it for a model that leaves fields out; it costs the sharing.",
        choices=("automatic", "held"),
    ),
    Param(
        "minutes",
        "int",
        ASK_MINUTES,
        "How long one answer is waited for.",
        low=1,
        high=ASK_MINUTES_CEILING,
    ),
)
_OTHER: Final = Param(
    "other_than",
    "task",
    None,
    "The task whose work is judged here. This task runs on the other subscription.",
)

_TASKS: Final = (
    TaskType(
        "workspace.clone",
        "Workspace",
        "Clone the repository",
        "Clone the project's repository from GitHub at a branch, with a token for that "
        "one clone, and start the run's own branch there. No agent takes part.",
        "sandbox",
        produces=("checkout",),
        params=(
            Param(
                "branch",
                "line",
                "",
                "The branch that is cloned, and that a pull request of the run is opened "
                "against. Empty: the project's default branch.",
                high=100,
                pattern=BRANCH,
                shape="a branch name: letters, digits, dots, hyphens, underscores and slashes",
            ),
            Param(
                "history",
                "int",
                HISTORY_COMMITS,
                "How many of the branch's last commits are looked at for which files "
                "change together: the names of what each changed, not the content. Find "
                "the files uses it. 0 reads none.",
                low=0,
                high=1000,
            ),
            Param(
                "at",
                "choice",
                "branch",
                "Where the clone stands. branch: at the head of the branch. pull_request: "
                "at the pull request the run opened, as it is now, so that the run goes "
                "on from its own change after GitHub's checks failed on it.",
                choices=("branch", "pull_request"),
            ),
        ),
    ),
    TaskType(
        "workspace.install",
        "Workspace",
        "Install the project",
        "Run the commands that install what the project needs, in order, with the "
        "network open to package registries. The first command that fails ends the run. "
        "No agent takes part.",
        "sandbox",
        needs=("checkout",),
        produces=("installed",),
        params=(
            Param(
                "commands",
                "commands",
                [],
                "The commands that install the project, one a line, run in the "
                "repository's folder. None: the project's own, from the project's page.",
            ),
        ),
    ),
    TaskType(
        "workspace.update",
        "Workspace",
        "Bring the pull request up to date",
        "Clone the repository at the pull request the run opened, fetch the branch it "
        "is for as it is now, and merge that branch in. Where nothing conflicts the "
        "merge is done and goes by “clean”. Where both changed the same files they "
        "are left with both sides marked and named in the run's notes, and it goes by "
        "“conflicts”: an agent resolves them next. No agent takes part here, and "
        "nothing reaches GitHub.",
        "sandbox",
        updates=True,
        needs=("pull_request", "conflicts"),
        produces=("checkout", "update"),
        outcomes=("clean", "conflicts"),
    ),
    TaskType(
        "workspace.provide",
        "Workspace",
        "Add to the sandbox",
        "Add to the run's sandbox what a step found missing, for this run alone: the "
        "sandbox image is not changed. What the platform knows how to add is named "
        "(playwright-chromium, postgres, redis, rust, go, python312, "
        "tmp-room, one-at-a-time); anything else is commands "
        "written here, run in the repository's folder with the network open to package "
        "registries, which put what they fetch on the run's own volume. Every later step "
        "is given it. A toolchain the project's own commands start and the image does "
        "not hold (Rust) is added by the platform before the project is installed, "
        "without a step having to fail for it. No agent takes part.",
        "sandbox",
        needs=("checkout",),
        outcomes=("ok",),
        params=(
            Param(
                "add",
                "line",
                "",
                "What the platform adds by itself, by name, separated by commas: "
                "playwright-chromium (the browser of the project's own Playwright), "
                "postgres, redis (a service beside every later step, empty at each start), "
                "rust (cargo, rustc, rustfmt, clippy of the version the repository asks "
                "for), go (the Go a go.mod asks for, where it is newer than the image's).",
                high=200,
                pattern=r"[a-z][a-z0-9-]{1,39}(\s*,\s*[a-z][a-z0-9-]{1,39}){0,5}",
                shape="names of what the platform adds, separated by commas",
            ),
            Param(
                "commands",
                "commands",
                [],
                "Commands that add something else, one a line, run in the repository's "
                "folder. A program they put in the folder $PROVIDED_BIN is found by name "
                "in every later step.",
            ),
            Param(
                "environment",
                "line",
                "",
                "Settings every later step is given, as NAME=value separated by spaces.",
                high=1200,
                pattern=r"[A-Z][A-Z0-9_]{0,60}=\S{0,300}(\s+[A-Z][A-Z0-9_]{0,60}=\S{0,300}){0,11}",
                shape="settings written as NAME=value, separated by spaces",
            ),
            Param(
                "title",
                "line",
                "",
                "What the commands add, in a few words: the run's agents are told so.",
                high=80,
            ),
            Param(
                "keep",
                "bool",
                False,
                "Keep what this step adds for the project, the names under add and the "
                "commands and settings written here alike: its next runs are given it "
                "before a step has to find the lack again (before their installation "
                "where this step stands before one, after it otherwise).",
            ),
            Param(
                "kept",
                "line",
                "",
                "Set by the platform on a step it adds itself: the names of the kept "
                "commands of the project that this step runs.",
                high=200,
                pattern=r"own-[0-9a-f]{8}(\s*,\s*own-[0-9a-f]{8}){0,5}",
                shape="names of kept commands, separated by commas",
            ),
        ),
    ),
    TaskType(
        "check.tests",
        "Deterministic checks",
        "Run the tests",
        "Run the project's test commands, without network. Before anything is changed it "
        "records what passes and what already fails. After a change it runs the same "
        "commands and compares: passed when all pass, failed when something fails that "
        "failed before as well (or there is nothing to compare with), regression when "
        "something that passed before the change fails now. No agent takes part.",
        "sandbox",
        gate=True,
        tested=("passed", "failed"),
        needs=("checkout",),
        produces=("baseline",),
        outcomes=("passed", "failed", "regression"),
        params=(
            Param(
                "commands",
                "commands",
                [],
                "The commands that run the tests, one a line, run in the repository's "
                "folder. None: the project's own, from the project's page.",
            ),
        ),
    ),
    TaskType(
        "check.reproduction",
        "Deterministic checks",
        "Run the bug's test",
        "Run the tests the run wrote for the bug it is about, and nothing else: before "
        "the fix they have to fail, which is what shows the bug; after it they have to "
        "pass. The first time, the tests are the test files the run added or changed; "
        "from then on, the same files. Each is run by the repository's own runner. "
        "Where none of them can be run alone, the project's test commands are run and "
        "compared, command by command, with before anything was changed. No agent "
        "takes part, and there is no network: a test that fails only because it could "
        "not reach another host shows nothing and is told as such (none), and so is a "
        "file in which the runner found no test. It does not "
        "stand in for Run the tests, which a change has to pass before it is published.",
        "bench",
        needs=("checkout", "change"),
        produces=("reproduction",),
        outcomes=("fails", "passes", "none"),
        params=(
            Param(
                "expect",
                "choice",
                "fail",
                "What the tests are expected to do here: fail, before the bug is fixed, "
                "or pass, after it. It decides how the step is told, not where the flow "
                "goes: that is said by the outcome.",
                choices=("fail", "pass"),
            ),
            Param(
                "commands",
                "commands",
                [],
                "How the bug's tests are run, when the repository's own runner is not "
                "enough: commands, one on each line, run in order up to the first that "
                "fails. {files} stands for the test files. None: the runner is found "
                "from the repository.",
            ),
            Param(
                "minutes",
                "int",
                10,
                "How long the bug's tests may take in all before they are stopped.",
                low=1,
                high=30,
            ),
        ),
    ),
    TaskType(
        "staging.version",
        "Staging",
        "What is installed on staging",
        "The platform reads from Argo CD what runs on the project's staging now: the "
        "revision the cluster is synchronized to, the images, and the version the "
        "project's own images carry. The run keeps it for the tasks after it, and where "
        'the run is about a bug nobody said where it was seen, the bug\'s "Seen in" is '
        "filled from it. No agent takes part and nothing in Argo CD is changed. A "
        "project with no staging, or one that cannot be read just now, goes on by the "
        "other outcome with the reason.",
        "bench",
        produces=("staging",),
        outcomes=("read", "unknown"),
    ),
    TaskType(
        "staging.reproduce",
        "Staging",
        "Reproduce on staging",
        "An agent is given the bug, what is installed on staging and where staging "
        "answers, and finds out whether the bug shows there. It writes one script that "
        "says so by itself, against the application's own hosts and with the test "
        "identity; it can change nothing in the repository and has no rights in the "
        "cluster. The platform then runs the script twice more without the agent: only "
        "a script that says the bug shows both times, with the same line, counts as "
        "showing it. It ends one of three ways: the bug shows, it does not show, or it "
        "cannot be told, with what was tried and what the report lacks. A bug that "
        "shows is confirmed by that.",
        "sandbox",
        account=True,
        staging=True,
        needs=("checkout", "staging"),
        produces=("reproduction",),
        outcomes=("shows", "does_not_show", "cannot_tell"),
        params=(_PROVIDERS, _MODELS, _MINUTES),
        prompt="staging_reproducer",
    ),
    TaskType(
        "staging.recheck",
        "Staging",
        "Check the fix on staging",
        "Once the fix runs on staging, the script that showed the bug there before the "
        "fix is run against it twice more, as it was kept. No agent takes part and no "
        "model is asked. Both runs say the bug does not show: gone. Both say it shows: "
        "it still shows. Anything else: it cannot be told. A bug no script showed on "
        "staging before the fix goes on by “none”.",
        "sandbox",
        staging=True,
        needs=("deployment",),
        produces=("staging_check",),
        outcomes=("gone", "shows", "unsure", "none"),
    ),
    TaskType(
        "fix.plan",
        "Fixing a bug",
        "Plan the fix",
        "The maker of the fix says, before it changes anything, what the cause of the "
        "bug is and what it will change: the cause as a place in the code and a reason, "
        "the files with what changes in each, how the bug's test will tell, and what "
        "else could be affected. It only reads. The plan stays with the run, for the "
        "reader of the plan and for the agents after it. It works on the subscription "
        "that writes in the run.",
        "sandbox",
        account=True,
        with_writer=True,
        needs=("checkout",),
        produces=("plan", "notes"),
        outcomes=("planned",),
        params=(_PROVIDERS, _MODELS, _MINUTES),
        prompt="fix_planner",
    ),
    TaskType(
        "fix.plan_check",
        "Fixing a bug",
        "Read the plan of the fix",
        "An agent of the other subscription reads the plan against the report and the "
        "code, before any code is written: is the cause it names what produces the bug, "
        "would the changes remove it, would the test tell. A plan it does not accept "
        "goes back to the planner with its objections, as often as this task says; "
        "after that the fix goes on, with the objections beside the plan as a note. It "
        "only reads.",
        "sandbox",
        account=True,
        needs=("checkout", "plan"),
        produces=("plan_check",),
        outcomes=("accepted", "rejected", "disputed"),
        params=(
            _OTHER,
            Param(
                "back",
                "int",
                1,
                "How often a plan that is not accepted goes back to the planner.",
                low=0,
                high=3,
            ),
            _MODELS,
            _MINUTES,
        ),
        prompt="fix_plan_checker",
    ),
    TaskType(
        "fix.review",
        "Fixing a bug",
        "Read the fix",
        "An agent of the other subscription reads the fix and answers four questions in "
        "a fixed shape: does the change remove the cause or hide the symptom; is the "
        "test the bug's; does it change more than the fix needs; what could it break. "
        "Each answer names the passage of the change it rests on, and the platform "
        "checks that the passage is in the change as it was collected: an answer whose "
        "passage is not there is asked for once more. Then it passes the change or asks "
        "for changes. A pass that says the change hides the symptom, or that the test "
        "is not the bug's, is not a pass. Whatever it changes while looking is thrown "
        "away.",
        "sandbox",
        account=True,
        reviewed=("pass",),
        needs=("change", "bundle"),
        produces=("review",),
        outcomes=("pass", "changes"),
        params=(_OTHER, _MODELS, _MINUTES),
        prompt="fix_reviewer",
    ),
    TaskType(
        "fix.verdict",
        "Fixing a bug",
        "Weigh the fix",
        "A decision model says how sure it is that the change fixes the bug and breaks "
        "nothing, from the report, the notes of the run, what the tests said and the "
        "change as it was collected. It approves nothing. A fix its reader passed goes "
        "on by “sound” where the number is as high as the project asks; a lower one, "
        "answers that do not hold together, or a reader's pass with a reservation, go "
        "on by “doubt”. The decision model and the number are the project's, under "
        "Reviews, Settings; a project that names none goes on by “unweighed”.",
        "model",
        needs=("review", "bundle"),
        produces=("weighing",),
        outcomes=("sound", "doubt", "unweighed"),
    ),
    TaskType(
        "fix.third",
        "Fixing a bug",
        "Read the fix a third time",
        "A fix that is in doubt is read by a third model, over its provider's API or by "
        "a subscription's client in a sandbox of its own, of "
        "another family than the one that made the change, in the same fixed shape as "
        "the reader's: four questions, each with a passage that is checked to be in the "
        "change. It passes the fix, sends it back with what to change, or leaves it in "
        "doubt, which waits for the administrator with the reasons. The model is the "
        "project's, under Reviews, Settings; a project that names none leaves the "
        "doubt as it is.",
        "model",
        needs=("review", "bundle"),
        produces=("weighing",),
        outcomes=("pass", "changes", "doubt"),
    ),
    TaskType(
        "workspace.checkout",
        "Workspace",
        "Check out and install",
        "Check the repository out at its default branch with a token for that one clone, "
        "and install what the project needs. With a baseline, run the project's tests "
        "once to know what already fails.",
        "sandbox",
        produces=("checkout",),
        retired="Clone the repository, Install the project and Run the tests",
        params=(
            Param("install", "bool", True, "Install what the project's manifest names."),
            Param("baseline", "bool", False, "Run the project's tests once, before any change."),
        ),
    ),
    TaskType(
        "agent.implement",
        "Agents",
        "Implement",
        "An agent changes the code to do what the item asks for. The platform commits "
        "what it changed.",
        "sandbox",
        account=True,
        writes=True,
        needs=("checkout",),
        produces=("change",),
        outcomes=("done",),
        params=(_PROVIDERS, _MODELS, _MINUTES),
        prompt="implementer",
    ),
    TaskType(
        "agent.review",
        "Review",
        "Review the change",
        "An agent of the other subscription reads the change and passes it, asks for "
        "changes or stops it. Whatever it changes while looking is thrown away.",
        "sandbox",
        account=True,
        reviewed=("pass",),
        needs=("change",),
        produces=("review",),
        outcomes=("pass", "changes"),
        params=(_OTHER, _MODELS, _MINUTES),
        prompt="reviewer",
    ),
    TaskType(
        "agent.change",
        "Your own",
        "Agent: change the code",
        "An agent does what your instruction says and may change the code. The platform "
        "commits what it changed. It counts as writing: the review, the tests, the "
        "collection and your decision have to follow before anything is published. It "
        "works on the subscription that first wrote in the run.",
        "sandbox",
        account=True,
        writes=True,
        needs=("checkout",),
        produces=("change",),
        outcomes=("done",),
        params=(_INSTRUCTION, _PROVIDERS, _MODELS, _MINUTES),
        prompt="own_change",
    ),
    TaskType(
        "agent.check",
        "Your own",
        "Agent: check",
        "An agent checks what your instruction says and passes it or asks for changes, "
        "with findings the next task is given. It only reads: whatever it changes is "
        "thrown away. It does not stand in for Review the change.",
        "sandbox",
        account=True,
        needs=("checkout",),
        produces=("check",),
        outcomes=("pass", "changes"),
        params=(_INSTRUCTION, _PROVIDERS, _MODELS, _MINUTES),
        prompt="own_check",
    ),
    TaskType(
        "agent.report",
        "Your own",
        "Agent: report",
        "An agent looks into what your instruction says and writes a report. It only "
        "reads. The report is shown with the run and given to the agents of the tasks "
        "that follow, as notes.",
        "sandbox",
        account=True,
        needs=("checkout",),
        produces=("notes",),
        outcomes=("done",),
        params=(_INSTRUCTION, _PROVIDERS, _MODELS, _MINUTES),
        prompt="own_report",
    ),
    TaskType(
        "code.find",
        "Code",
        "Find the files",
        "Finds the files of the repository the run is about, on a map of the code that "
        "the platform reads from the code itself: what each file defines, what it "
        "imports, and which tests cover it. It goes by the words of the run's item (and "
        "of what an earlier task found or what failed), and adds the neighbours of the "
        "best files. Each file comes with why. No agent and no model takes part.",
        "bench",
        needs=("checkout",),
        produces=("found",),
        outcomes=("found", "none"),
        params=(
            Param(
                "words",
                "line",
                "",
                "Words to look for beside the ones of the run's item.",
                high=300,
            ),
            Param("limit", "int", 20, "How many files at most.", low=1, high=FOUND_CEILING),
            Param(
                "neighbours",
                "bool",
                True,
                "Add what the best files import, what imports them, and their tests.",
            ),
        ),
    ),
    TaskType(
        "code.suspects",
        "Code",
        "Where the bug most likely is",
        "Ranks the files of the code by how likely the item's bug is in them, and leaves "
        "the ten most likely, each with why, as a note for the agents after it; with them "
        "the fixes of the closed bugs most like this one, where their fix is known. "
        "Three readings are put together: the map of the code in the run's own checkout, "
        "how close the report lies to each file, and the ranking service's second reader. "
        "No model is asked, and the same report and checkout give the same ten. It is "
        "where to start reading, not a finding.",
        where="bench",
        needs=("checkout",),
        produces=("suspects",),
        outcomes=("found", "none"),
        params=(
            Param(
                "words",
                "line",
                "",
                "Words to rank by beside the ones of the run's item.",
                high=300,
            ),
        ),
    ),
    TaskType(
        "code.suspects_measured",
        "Code",
        "Gather what the map says of past bugs",
        "Asks the map of the code, for every closed bug of the project whose fix is "
        "known, which files the bug is most likely in, and keeps the answers. The "
        "platform then ranks them as it does for a new bug and counts how often a file "
        "the fix changed is among the ten. No model is asked.",
        where="bench",
        needs=("checkout",),
        produces=("candidates",),
        outcomes=("gathered", "none"),
    ),
    TaskType(
        "code.read",
        "Code",
        "Read the files",
        "Reads files of the repository for the tasks that follow: the ones it names, or "
        "the ones Find the files found. A model that is asked afterwards is given them. "
        "A file that is longer than allowed is read from its start and says so; a file "
        "outside the repository, or one named like a secret, is never read.",
        "bench",
        needs=("checkout",),
        produces=("sources",),
        params=(
            Param(
                "paths",
                "line",
                "",
                "The files to read, as paths in the repository separated by spaces. "
                "Empty: the files found.",
                high=2000,
            ),
            Param("lines", "int", 600, "The lines read of each file at most.", low=20, high=5000),
            Param(
                "characters",
                "int",
                200_000,
                "The characters read in all at most.",
                low=1000,
                high=600_000,
            ),
        ),
    ),
    TaskType(
        "code.run",
        "Code",
        "Run a command",
        "Runs commands in the run's workbench and says whether they passed: the ones it "
        "names, or the project's test commands. What failed is given to the task that "
        "follows. It is a quick look while the work goes on, without the network; it "
        "does not stand in for Run the tests, which a change has to pass before it is "
        "published.",
        "bench",
        needs=("checkout",),
        produces=("checked",),
        outcomes=("passed", "failed"),
        params=(
            Param(
                "commands",
                "commands",
                [],
                "The commands, one on each line. None: the project's test commands.",
            ),
        ),
    ),
    TaskType(
        "code.tests",
        "Code",
        "Run the related tests",
        "Finds the tests that cover what the run changed (a test that imports a changed "
        "file, one named after it, a Go test of its package) and runs them, each kind by "
        "the repository's own runner: pytest, vitest, jest, node --test, go test. What "
        "failed is given to the task that follows. It takes seconds where the whole "
        "suite takes minutes; it does not stand in for Run the tests, which a change "
        "has to pass before it is published.",
        "bench",
        needs=("checkout",),
        produces=("checked",),
        outcomes=("passed", "failed", "none"),
        params=(
            Param(
                "paths",
                "line",
                "",
                "The files whose tests are run, with spaces between them. Empty: what the "
                "run changed.",
                high=2000,
            ),
            Param("limit", "int", 20, "How many test files are run at most.", low=1, high=60),
            Param(
                "commands",
                "commands",
                [],
                "How the related tests are run, when the repository's own runner is not "
                "enough: commands, one on each line, run in order up to the first that "
                "fails. {files} stands for the test files. None: the runner is found "
                "from the repository.",
            ),
            Param(
                "minutes",
                "int",
                10,
                "How long the tests may take in all before they are stopped.",
                low=1,
                high=30,
            ),
        ),
    ),
    TaskType(
        "code.digest",
        "Code",
        "Pick the files to summarise",
        "Picks the next files of code that have no summary of what they now say, the "
        "files most of the code imports first, and reads them for the task that "
        "summarises. A loop goes round it: led back to, it picks the next batch, until "
        "none is left or it has been come to as often as it may. Summaries are kept "
        "with the project and are what Find the files looks in beside the code.",
        "bench",
        needs=("checkout",),
        produces=("batch",),
        outcomes=("files", "none"),
        loops=True,
        params=(
            Param(
                "steps",
                "int",
                20,
                "How many times it is come to in one run at most. The last time it picks "
                "nothing and says how many files still wait.",
                low=2,
                high=LOOP_STEPS_CEILING,
            ),
            Param("limit", "int", 12, "How many files one batch has at most.", low=1, high=40),
            Param(
                "groups",
                "int",
                1,
                "How many such groups of files are picked at a time. More than one is for "
                "a model that is asked in a batch: each group is one question of it.",
                low=1,
                high=20,
            ),
            Param("lines", "int", 300, "The lines read of each file at most.", low=20, high=2000),
            Param(
                "characters",
                "int",
                60_000,
                "How long the files of one batch may be in all.",
                low=2000,
                high=400_000,
            ),
            Param("tests", "bool", False, "Summarise test files as well."),
        ),
    ),
    TaskType(
        "code.apply",
        "Code",
        "Apply the edits",
        "Applies the edits a model wrote to the checkout, and the platform commits them. "
        "All of them are applied or none is: an edit whose text is not in the file "
        "exactly once, that touches a file that may not be changed, or that leaves a "
        "file that is no longer what its name says, is refused, with why, for the model "
        "to do better. A change made this way is a change like an agent's: it is "
        "reviewed, tested, scanned, collected and decided on before it is published.",
        "bench",
        writes=True,
        needs=("checkout", "edits"),
        produces=("change",),
        outcomes=("applied", "refused"),
    ),
    TaskType(
        "model.edit",
        "Models",
        "Ask a model: write the change",
        "The platform asks a model over a provider's API to write the change your "
        "instruction and the run's item ask for, as edits: replace this text in that "
        "file, write this file, delete that one. The model changes nothing itself and "
        "has no tools: it goes by the files a task before it read, and Apply the edits "
        "carries its edits out. When they could not be applied, or tests failed, it is "
        "asked again with why.",
        "model",
        produces=("edits",),
        outcomes=("edits", "nothing"),
        params=_ASKED,
    ),
    TaskType(
        "model.choose",
        "Models",
        "Ask a model: choose the next step",
        "The heart of a loop. The platform asks a model what to do next and goes the "
        "way it chooses: search (lead it to Find the files), read (Read the files), "
        "edit (Ask a model: write the change, then Apply the edits), check (Run a "
        "command), other (any task of yours) or done. Lead each of those tasks back "
        "here, and the model is asked again with what came of it, until it says done. "
        "It keeps a plan and notes from one step to the next, is told what happened so "
        "far, and has the files in hand that were read. A way that leads nowhere is not "
        "offered. Coming back here is not a round: the loop has its own limit of steps.",
        "model",
        loops=True,
        produces=("plan",),
        outcomes=WAYS,
        params=(
            *(param for param in _ASKED if param.name not in ("with_change",)),
            Param(
                "steps",
                "int",
                LOOP_STEPS,
                "How often the model may be asked in a run before the loop gives up.",
                low=2,
                high=LOOP_STEPS_CEILING,
            ),
        ),
    ),
    TaskType(
        "model.judge",
        "Models",
        "Ask a model: judge",
        "The platform asks a model over a provider's API to judge what your instruction "
        "says, and the model passes it or asks for changes, with findings the next task "
        "is given. No sandbox runs and no tools are used: the model goes by what the "
        "platform puts before it (what the run is about, the notes of earlier tasks, the "
        "collected change). It does not stand in for Review the change.",
        "model",
        produces=("check",),
        outcomes=("pass", "changes"),
        params=_ASKED,
    ),
    TaskType(
        "model.report",
        "Models",
        "Ask a model: report",
        "The platform asks a model over a provider's API what your instruction says, and "
        "the model writes a report. No sandbox runs and no tools are used. The report is "
        "shown with the run and given to the tasks that follow, as notes.",
        "model",
        produces=("notes",),
        outcomes=("done",),
        params=_ASKED,
    ),
    TaskType(
        "model.summarise",
        "Models",
        "Ask a model: summarise files",
        "The platform asks a model over a provider's API what each of the files that "
        "were picked is for, and keeps the answers with the project, each with the "
        "content it was written from. A file is asked about again only when it has "
        "changed. No sandbox runs and no tools are used.",
        "model",
        needs=("batch",),
        produces=("summaries",),
        outcomes=("written", "nothing"),
        params=tuple(
            param
            for param in _ASKED
            if param.name
            in (
                "provider",
                "model",
                "then_provider",
                "then_model",
                "effort",
                "asked",
                "hours",
                "late",
                "tokens",
                "minutes",
            )
        ),
    ),
    TaskType(
        "check.secrets",
        "Deterministic checks",
        "Scan for secrets",
        "Scan what the change added for anything that looks like a credential, a token "
        "or a key. One found ends the run: nothing of it is published. No agent takes "
        "part.",
        "sandbox",
        gate=True,
        scanned=("ok",),
        needs=("checkout", "change"),
        produces=("scanned",),
    ),
    TaskType(
        "check.change",
        "Deterministic checks",
        "Test and scan",
        "The project's tests, without network, compared with what failed before the "
        "change, and a scan of the change for secrets. No agent takes part.",
        "sandbox",
        gate=True,
        tested=("ok",),
        scanned=("ok",),
        retired="Run the tests and Scan for secrets",
        needs=("checkout", "change"),
        produces=("verified",),
        outcomes=("ok", "regression"),
    ),
    TaskType(
        "change.collect",
        "Records",
        "Collect the change",
        "Hand the change to the platform file by file. A change to continuous "
        "integration or to the agents' own configuration is refused.",
        "sandbox",
        needs=("change",),
        produces=("bundle",),
    ),
    TaskType(
        "people.approval",
        "People",
        "Wait for the administrator",
        "The run waits. The administrator reads the change and, with the password, "
        "publishes it or discards it.",
        "platform",
        approval=True,
        needs=("bundle",),
        produces=("decision",),
        outcomes=("publish", "discard"),
    ),
    TaskType(
        "github.pull_request",
        "GitHub",
        "Open a pull request",
        "The platform writes the change as one commit on a new branch and opens a pull "
        "request. Nothing is merged and no existing branch is moved.",
        "platform",
        publishes=True,
        needs=("bundle", "decision"),
        produces=("pull_request",),
    ),
    TaskType(
        "github.checks",
        "GitHub",
        "Wait for GitHub's checks",
        "Wait until GitHub has finished the checks it runs on the pull request the run "
        "opened (the repository's GitHub Actions, and what other services report), and "
        "go on by how they ended. No sandbox runs meanwhile and no agent takes part. A "
        "pull request somebody merged on GitHub meanwhile goes by “merged”, and the "
        "run says how its checks stood; one that was closed ends the run. One that "
        "conflicts with the branch it is for goes by “conflicts” where the flow leads "
        "on from there: GitHub runs no workflows on it while it does.",
        "platform",
        checked=("passed",),
        needs=("pull_request",),
        produces=("checks",),
        outcomes=("passed", "failed", "merged", "conflicts"),
        params=(
            Param(
                "minutes",
                "int",
                CHECKS_MINUTES,
                "How long the checks may take. Checks that have not finished by then "
                "count as failed.",
                low=5,
                high=CHECKS_MINUTES_CEILING,
            ),
            Param(
                "allow_none",
                "bool",
                False,
                "Count a pull request GitHub runs no checks on as passed. Off: it counts "
                "as failed, so nothing is merged that nothing checked.",
            ),
        ),
    ),
    TaskType(
        "github.rerun",
        "GitHub",
        "Run the failed checks again",
        "Start the failed jobs of GitHub Actions on the run's pull request again, once "
        "for a commit. A check that passes the second time was no failure of the change. "
        "No agent takes part.",
        "platform",
        needs=("pull_request", "checks"),
        outcomes=("again", "no"),
    ),
    TaskType(
        "github.failed_check",
        "GitHub",
        "Read a failed check",
        "Read what failed on the run's pull request: the failing jobs' logs, cut to the "
        "failure, the files they name, and whether the same checks fail on the branch "
        "without the change. What is read is left for the agent that repairs. Where the "
        "failure names a file the branch has changed since, the pull request is first "
        "brought up to date, once: GitHub checks both together. No model is asked. When "
        "the repairs are used up the run ends and the pull request stays open.",
        "platform",
        returns=True,
        needs=("pull_request", "checks"),
        produces=("failed_check", "conflicts"),
        outcomes=("read", "behind"),
        params=(
            Param(
                "rounds",
                "int",
                REPAIR_ROUNDS,
                "How often the run repairs failed checks on its pull request before it "
                "ends and leaves the pull request open.",
                low=0,
                high=REPAIR_ROUNDS_CEILING,
            ),
        ),
    ),
    TaskType(
        "github.push",
        "GitHub",
        "Add the repair to the pull request",
        "The platform writes the collected repair as one commit on top of the pull "
        "request the run opened. No other branch is moved and nothing is merged.",
        "platform",
        publishes=True,
        adds=True,
        needs=("bundle", "pull_request", "failed_check"),
    ),
    TaskType(
        "github.conflicts",
        "GitHub",
        "Read what it conflicts with",
        "Where the run's pull request conflicts with the branch it is for: read how far "
        "that branch has moved on, and count the update. The run then brings the pull "
        "request up to date in a sandbox. No model is asked. When the updates are used "
        "up the run ends and the pull request stays open.",
        "platform",
        returns=True,
        needs=("pull_request",),
        produces=("conflicts",),
        outcomes=("read",),
        params=(
            Param(
                "rounds",
                "int",
                UPDATE_ROUNDS,
                "How often the run brings its pull request up to date before it ends "
                "and leaves the pull request open.",
                low=0,
                high=UPDATE_ROUNDS_CEILING,
            ),
        ),
    ),
    TaskType(
        "github.update",
        "GitHub",
        "Add the update to the pull request",
        "The platform writes what the sandbox merged as one commit on the pull request "
        "the run opened: a merge of the branch it is for into it, with the conflicts "
        "resolved as the agent left them. A file that still carries git's marks of a "
        "conflict stops it. No other branch is moved and nothing is merged into the "
        "branch itself.",
        "platform",
        publishes=True,
        adds=True,
        needs=("bundle", "pull_request", "update"),
    ),
    TaskType(
        "github.merge",
        "GitHub",
        "Merge the pull request",
        "The platform merges the pull request the run opened into the branch it was "
        "opened against, as it stood when GitHub's checks passed it. The checks are read "
        "again at that moment: what is no longer green is not merged, and goes by "
        "“changed” (back to Wait for GitHub's checks, where the flow leads there). "
        "One that conflicts with that branch goes by “conflicts” where the flow leads "
        "on from there, and is brought up to date. A pull request GitHub refuses to "
        "merge for another reason stays open and the run says why.",
        "platform",
        publishes=True,
        merges=True,
        needs=("pull_request", "checks"),
        produces=("merge",),
        outcomes=("ok", "changed", "conflicts"),
        params=(
            Param(
                "method",
                "choice",
                "squash",
                "How it is merged: squash puts the change on the branch as one commit, "
                "merge adds a merge commit, rebase puts the pull request's commits on top.",
                choices=MERGE_METHODS,
            ),
            Param(
                "word",
                "bool",
                False,
                "Wait for the administrator's word once the checks are green where the "
                "project is set to ask, or where something is not in order: nothing "
                "checked it, a person asked for changes on GitHub, it is a draft or it "
                "conflicts. Off: it merges as soon as the checks pass, as the decision "
                "to publish said.",
            ),
        ),
    ),
    TaskType(
        "deploy.argocd",
        "Staging",
        "Deployed on staging",
        "Bring what the run merged to the project's staging and wait until it runs "
        "there: the application of Argo CD is synchronized, healthy, and its own images "
        "are built from the merge or from a commit after it. Where the project says how "
        "a merge reaches its staging, the platform starts the workflow that builds what "
        "was merged and follows it, writes the version it built to the file that "
        "deploys staging or waits for what writes it, and one build serves every run "
        "whose merge it holds. Where the project says the platform may, Argo CD is "
        "asked to synchronize once what it would install holds the merge; otherwise the "
        "platform waits and says for what. No sandbox runs meanwhile and no agent takes "
        "part. When the time is up, or a build fails twice, the run ends and says where "
        "it stood: not built, built and not written, written and not synchronized, or "
        "synchronized and not healthy. An application that stays unhealthy is said at "
        "once. Nothing is rolled back. A project with no staging goes on by “none”.",
        "platform",
        returns=True,
        needs=("merge",),
        produces=("deployment",),
        outcomes=("deployed", "none"),
        params=(
            Param(
                "minutes",
                "int",
                DEPLOY_MINUTES,
                "How long the merge may take to run on staging, from the merge. Where "
                "the project says how a merge reaches its staging, the time it names "
                "there holds.",
                low=5,
                high=DEPLOY_MINUTES_CEILING,
            ),
        ),
    ),
    TaskType(
        "staging.result",
        "Staging",
        "Say what staging showed of the fix",
        "After “Check the fix on staging”. The bug no longer shows: its issue is told so "
        "in a comment that names the pull request and the version on staging, is closed "
        "where the merge did not close it, and the bug stands as fixed and verified. It "
        "still shows: the issue is opened again with what the script said, the queue the "
        "run is of is held, and the run ends as failed. It could not be told: nothing is "
        "written and the bug stays fixed, not verified.",
        "platform",
        publishes=True,
        needs=("deployment", "staging_check"),
    ),
    TaskType(
        "control.part",
        "Control",
        "Run a part",
        "Runs a part here: a flow of the library that is marked as a part, written once "
        "for every flow that runs it. The part's tasks run as tasks of this flow, named "
        "after this task, and every rule is checked on them. It ends the ways the part "
        "can be left, and this flow says where each goes on.",
        "part",
        outcomes=(),
        params=(
            Param(
                "part",
                "part",
                "",
                "Which part is run. It has to be in force; a run keeps the version it "
                "started with.",
            ),
        ),
    ),
    TaskType(
        "control.when",
        "Control",
        "If",
        "Ask something about the run and go on by yes or by no: about the item, the "
        "project, the round, the files the change touches, or how an earlier task ended. "
        "Nothing runs here and no agent is asked.",
        "control",
        outcomes=("yes", "no"),
        params=(
            Param(
                "condition",
                "condition",
                LEGACY,
                "What is asked. The flow goes on by yes when it holds and by no when it "
                "does not. Something the run does not know reads as empty.",
            ),
        ),
    ),
    TaskType(
        "control.each",
        "Control",
        "For each",
        "Run the tasks that follow once for every entry of a list an earlier task "
        "produced, one after the other, up to a fixed number.",
        "control",
        outcomes=("item", "done"),
        params=(
            Param("over", "choice", "areas", "The list to go through.", choices=("areas",)),
            Param(
                "max",
                "int",
                AREAS_CEILING,
                "The most entries that are gone through.",
                low=1,
                high=AREAS_CEILING,
            ),
        ),
    ),
    TaskType(
        "agent.plan_areas",
        "Agents",
        "Plan the areas",
        "An agent reads how the repository is laid out and splits it into areas, the "
        "riskiest first, each small enough to audit thoroughly.",
        "sandbox",
        account=True,
        needs=("checkout",),
        produces=("areas",),
        outcomes=("areas", "none"),
        params=(_PROVIDERS, _MODELS, _MINUTES),
        prompt="planner",
    ),
    TaskType(
        "agent.audit",
        "Agents",
        "Audit",
        "An agent looks for defects within its scope and reports candidate findings, "
        "each with a minimal reproduction. It changes nothing.",
        "sandbox",
        account=True,
        needs=("checkout",),
        produces=("candidates",),
        outcomes=("candidates", "nothing"),
        params=(_PROVIDERS, _MODELS, _MINUTES),
        prompt="auditor",
    ),
    TaskType(
        "agent.verify",
        "Review",
        "Verify the findings",
        "An agent of the other subscription reproduces every candidate independently, "
        "with a positive and a negative control, as many times as there are rounds. No "
        "round is shown another.",
        "sandbox",
        account=True,
        needs=("candidates",),
        produces=("verification",),
        outcomes=("done",),
        params=(
            _OTHER,
            _MODELS,
            Param(
                "rounds",
                "int",
                2,
                "How many independent reproductions decide a finding.",
                low=1,
                high=VERIFY_ROUNDS_CEILING,
            ),
            _MINUTES,
        ),
        prompt="verifier",
    ),
    TaskType(
        "agent.audit_application",
        "Agents",
        "Audit the running application",
        "An agent opens the project's application in a browser, goes through it, and "
        "reports candidate findings, each with the steps in the browser that show it. It "
        "reaches the application's own hosts and nothing else, and changes nothing in the "
        "repository.",
        "sandbox",
        account=True,
        application=True,
        needs=("checkout",),
        produces=("candidates",),
        outcomes=("candidates", "nothing"),
        params=(_PROVIDERS, _MODELS, _MINUTES),
        prompt="application_auditor",
    ),
    TaskType(
        "agent.verify_application",
        "Review",
        "Verify in the application",
        "An agent of the other subscription repeats every candidate in a browser of its "
        "own, with a positive and a negative control, as many times as there are rounds.",
        "sandbox",
        account=True,
        application=True,
        needs=("candidates",),
        produces=("verification",),
        outcomes=("done",),
        params=(
            _OTHER,
            _MODELS,
            Param(
                "rounds",
                "int",
                1,
                "How many independent repetitions decide a finding.",
                low=1,
                high=VERIFY_ROUNDS_CEILING,
            ),
            _MINUTES,
        ),
        prompt="application_verifier",
    ),
    TaskType(
        "findings.propose",
        "Records",
        "Propose the confirmed findings",
        "The platform decides from the rounds of verification which findings are "
        "confirmed and adds those to the backlog as proposed items.",
        "platform",
        needs=("candidates",),
        produces=("items",),
        params=(
            Param(
                "kind",
                "choice",
                "finding",
                "What the items are: a finding is a defect, a clean-up changes nothing "
                "the code does, and the other two are what looking at the running "
                "application found.",
                choices=ITEM_KINDS,
            ),
        ),
    ),
    TaskType(
        "agent.discover",
        "Agents",
        "Look for enhancements",
        "An agent proposes improvements, each backed by places in the repository that "
        "show the problem. It changes nothing.",
        "sandbox",
        account=True,
        needs=("checkout",),
        produces=("proposals",),
        outcomes=("proposals", "nothing"),
        params=(_PROVIDERS, _MODELS, _MINUTES),
        prompt="discoverer",
    ),
    TaskType(
        "agent.review_proposals",
        "Review",
        "Review the proposals",
        "An agent of the other subscription reviews each proposal as a product "
        "specification and approves it, asks for changes or stops it.",
        "sandbox",
        account=True,
        needs=("proposals",),
        produces=("reviews",),
        outcomes=("done",),
        params=(_OTHER, _MODELS, _MINUTES),
        prompt="proposal_reviewer",
    ),
    TaskType(
        "proposals.propose",
        "Records",
        "Propose the approved enhancements",
        "The platform adds the proposals the review approved to the backlog as proposed "
        "items. They wait for the administrator.",
        "platform",
        needs=("proposals",),
        produces=("items",),
    ),
)
# Who does it: every task an agent works in, and every task that asks a model, can
# name one of the administrator's agents.
AGENT: Final = Param(
    "agent",
    "agent",
    "",
    "Which of your agents does this task. Its standing instructions and its skills go "
    "with the task, and what the task leaves open (the subscriptions, the model, the "
    "time) comes from it. None: the task as it is set here.",
)
PAID: Final = Param(
    "paid",
    "choice",
    "subscription",
    "What the agent's work is paid by: the subscription its client is signed in to, or "
    "an API key, by the token. With a key the client reaches its provider through the "
    "platform's gateway and is never given the key: Anthropic's for Claude, OpenAI's "
    "for ChatGPT. Or an OpenRouter key: Codex then works with the model you name at "
    "OpenRouter, with the tools every agent has. That is for a task that writes a "
    "change; a review stays with a subscription's agent.",
    choices=("subscription", "api", "openrouter"),
)
# The ways of paying that give the step an account with an API key.
PAID_BY_KEY: Final = ("api", "openrouter")
ROUTED: Final = Param(
    "routed_model",
    "line",
    "",
    "The model at OpenRouter the agent works with, when it is paid by an OpenRouter key.",
    high=100,
    pattern=MODEL_NAME.pattern,
    shape=_NAME_OF_A_MODEL,
)
TASKS: Final = {
    task.key: replace(task, params=(*task.params, *((PAID, ROUTED) if task.account else ()), AGENT))
    if task.account or task.where == "model"
    else task
    for task in _TASKS
}

# Typed review tasks are executed by the durable project review workers.


def _decision_params(task: str) -> tuple[Param, ...]:
    provider, model = reviews.decision_route(task, {})
    return (
        Param(
            "decision_provider",
            "choice",
            provider,
            "Native Decisions API account.",
            choices=("openai", "openrouter"),
        ),
        Param(
            "decision_model",
            "line",
            model,
            "Model for link and scope judgments.",
            high=100,
            pattern=MODEL_NAME.pattern,
        ),
        Param("ordered_score", "bool", False, "Also score the strength of the source evidence."),
        *_ROUTING,
    )


for task_key, title, summary, needs, produces, params in (
    (
        reviews.GRAPH,
        "Read project relationships",
        "Read planning records, declared parents and active project connections.",
        (),
        ("relationships",),
        (
            Param(
                "connected",
                "bool",
                True,
                "Include issues and Stories from directly connected projects.",
            ),
        ),
    ),
    (
        reviews.RANK,
        "Find related records",
        "Keep known links, rank other Stories by text, and flag weak evidence.",
        ("relationships",),
        ("candidates",),
        (
            Param(
                "limit",
                "int",
                8,
                "Ranked Stories per issue, in addition to existing links.",
                low=1,
                high=32,
            ),
            Param(
                "prerequisites", "bool", True, "Find issues named as necessary inputs for a Story."
            ),
        ),
    ),
    (
        reviews.REUSE,
        "Reuse review decisions",
        "Find positive and negative comparisons with current source and model revisions.",
        ("candidates",),
        ("decisions",),
        (),
    ),
    (
        reviews.WIKI,
        "Read wiki evidence",
        "Extract cited criteria and source passages for each candidate.",
        ("candidates",),
        ("evidence_pages",),
        (
            Param(
                "characters",
                "int",
                850,
                "Target length for verbatim evidence passages.",
                low=250,
                high=2400,
            ),
        ),
    ),
    (
        reviews.DECISION,
        "Review issue links with Decisions",
        "Judge the link and coverage of an original issue–Story pair for administrator review.",
        ("candidates",),
        ("decision_judgment",),
        _decision_params(reviews.DECISION),
    ),
    (
        reviews.SECOND_OPINION,
        "Check a negative or uncertain decision",
        "Ask a second decision model about the same original sources when the first verdict "
        "is unrelated, incomplete or contradictory.",
        ("decision_judgment",),
        ("advisory_judgment",),
        _decision_params(reviews.SECOND_OPINION),
    ),
    (
        reviews.COMPARE,
        "Compare original and wiki evidence",
        "Compare the same sample twice with an Accounts model under an explicit pilot cap.",
        ("evidence_pages",),
        ("comparison",),
        (),
    ),
):
    TASKS[task_key] = TaskType(
        task_key,
        "Review evidence",
        title,
        summary,
        "review",
        needs=needs,
        produces=produces,
        params=params,
    )

TASKS["review.guidance"] = TaskType(
    "review.guidance",
    "Reviews",
    "Add review instructions",
    "Apply these instructions to the selected stage before the review task.",
    "review",
    params=(
        Param("instruction", "text", "", "Instructions for the reviewer.", high=8000),
        Param("stage", "choice", "all", "Review stage.", choices=reviews.STAGES),
    ),
)
for review_action, (review_name, review_summary) in reviews.ACTIONS.items():
    TASKS["review." + review_action] = TaskType(
        "review." + review_action,
        "Reviews",
        review_name,
        review_summary,
        "review",
        params=(
            *(
                (
                    Param(
                        "method",
                        "choice",
                        "standard",
                        "Method for advisory issue selection and classification.",
                        choices=("standard", "rerank", "decision"),
                    ),
                    Param(
                        "rank_model",
                        "line",
                        "",
                        "Optional Accounts provider:model used for reranking.",
                        high=120,
                    ),
                    *_decision_params(reviews.DECISION)[:2],
                )
                if review_action == "supervisor"
                else ()
            ),
            *_ROUTING,
            Param(
                "generation",
                "line",
                "",
                "Generation model from Accounts. Leave empty to use the project selection.",
                high=120,
            ),
            Param(
                "instruction",
                "line",
                "",
                "Additional instructions applied to every stage.",
                high=2000,
            ),
            Param(
                "max_output",
                "int",
                None,
                "Maximum output tokens per call, within the stage limit.",
                low=1,
                high=32768,
            ),
        ),
    )

BUDGETS: Final = {
    "rounds": Param(
        "rounds",
        "int",
        MAX_ROUNDS,
        "How often a task may be gone back to before the run gives up.",
        low=1,
        high=ROUNDS_CEILING,
    ),
    "minutes": Param(
        "minutes",
        "int",
        MINUTES_DEFAULT,
        "How long a run may take in all before no further task is started.",
        low=10,
        high=MINUTES_CEILING,
    ),
    "tokens": Param(
        "tokens",
        "int",
        None,
        "How many tokens the agents of a run may use in all; empty for no limit.",
        low=10_000,
        high=TOKENS_CEILING,
    ),
    "dollars": Param(
        "dollars",
        "int",
        None,
        "What a run's questions to models over an API may cost in all, in US dollars; "
        "empty for no limit. It counts the models whose account says what they cost.",
        low=1,
        high=DOLLARS_CEILING,
    ),
}


def loop_steps(params: dict[str, Any]) -> int:
    """How often a task a loop goes round may be come to, within the platform's ceiling."""
    try:
        wanted = int(params.get("steps") or LOOP_STEPS)
    except (TypeError, ValueError):
        wanted = LOOP_STEPS
    return max(2, min(wanted, LOOP_STEPS_CEILING))


def catalogue() -> list[dict[str, Any]]:
    """The tasks as the console shows them."""
    return [task.as_dict() for task in TASKS.values()]


def budget(name: str, budgets: dict[str, Any]) -> int | None:
    """A budget of a flow, within the platform's ceiling whatever the document says."""
    param = BUDGETS[name]
    value = budgets.get(name, param.default)
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return int(param.default) if param.default is not None else None
    return max(param.low or number, min(number, param.high or number))
