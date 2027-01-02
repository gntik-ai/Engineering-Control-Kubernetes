"""After the pull request: a flaky job is run again, what is red is read and repaired on
the same pull request, a failure that is not the change's gets a commit of its own, and
what is green is merged on the administrator's word, or by itself where the project is
set so."""

from __future__ import annotations

import copy
import time
from dataclasses import replace
from typing import Any
from uuid import UUID

import httpx
import pytest

from engineering_control.dashboard.without_asking import WithoutAsking
from engineering_control.engine import amend, checks_reading, parts, provide, validate
from engineering_control.engine.builtin import BUILTIN, REPAIR
from engineering_control.engine.catalogue import REPAIR_ROUNDS, TASKS
from engineering_control.engine.document import parse
from engineering_control.engine.simulate import simulate
from engineering_control.engine.tasks import Checks, Services, publishes_unasked
from engineering_control.github_app import ChangedFile, GitHubAppError
from tests.test_sandbox_delivery import (  # noqa: F401 - ``world`` is a fixture
    BASE,
    BUNDLE,
    HEAD,
    REPOSITORY,
    _implemented,
    _log,
    _ran,
    _reviewed,
    _verified,
    asks_before_merging,
    world,
)

SHA = "e" * 40
REPAIRED = "1" * 40
PROJECT = "falcone-workflow"
LOG = "\n".join(
    [
        "2026-12-04T07:00:00.0000000Z ##[group]Run npm test",
        *(f"2026-12-04T07:00:01.{n:07d}Z ok {n} passes" for n in range(200)),
        "2026-12-04T07:00:02.0000000Z FAIL src/session.test.ts",
        "2026-12-04T07:00:02.1000000Z   \x1b[31mAssertionError: expected 3600 to be 60\x1b[0m",
        "2026-12-04T07:00:02.2000000Z     at src/session.ts:41:7",
        "2026-12-04T07:00:03.0000000Z Tests: 1 failed, 200 passed",
        "2026-12-04T07:00:03.1000000Z ##[error]Process completed with exit code 1.",
    ]
)


def _check(
    name: str,
    conclusion: str | None = "success",
    *,
    status: str = "completed",
    number: int = 0,
    run: int = 0,
    job: int = 0,
) -> dict[str, Any]:
    found: dict[str, Any] = {"name": name, "status": status, "conclusion": conclusion}
    if number:
        found["id"] = number
    if run:
        found["details_url"] = f"https://github.com/{REPOSITORY}/actions/runs/{run}/job/{job}"
    return found


def _cloned(commit: str) -> str:
    return _log([_ran("checkout", f"{commit}\n"), _ran("install 1")])


async def _published(world: Any, **known: Any) -> dict[str, Any]:  # noqa: F811
    """A delivery by the platform's own flow, decided and published. ``known`` is what
    the run is to know by then, beyond what it gathered itself."""
    if not getattr(world, "accounts_made", False):
        world.account("ChatGPT one", "chatgpt")
        world.account("Claude one", "claude")
        world.accounts_made = True
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await _to_the_decision(world)
    assert world.run(run["id"])["state"] == "waiting"
    if known:
        world.runs.merge_data(UUID(run["id"]), known)
    world.runs.decide(UUID(run["id"]), "publish")
    await world.launcher.tick()
    shown: dict[str, Any] = world.run(run["id"])
    return shown


async def _to_the_decision(world: Any) -> None:  # noqa: F811
    for name, log in (
        ("prepare", _cloned(BASE)),
        ("implement", _implemented()),
        ("review", _reviewed()),
        ("verify", _verified()),
        ("bundle", _log([_ran("bundle", "2 files")], artifact=BUNDLE)),
    ):
        await world.step(name, log)


async def _repaired(world: Any) -> None:  # noqa: F811
    """The steps of one repair, from the clone at the pull request to the collection."""
    for name, log in (
        ("restore", _cloned(world.hub.pull_sha)),
        ("reinstall", _cloned(world.hub.pull_sha)),
        ("repair", _implemented()),
        ("reread", _reviewed()),
        ("reverify", _verified()),
        ("rescan", _verified()),
        (
            "rebundle",
            _log(
                [_ran("bundle", "1 file")],
                artifact={**BUNDLE, "base": world.hub.pull_sha, "files": BUNDLE["files"][:1]},
            ),
        ),
    ):
        await world.step(name, log)


@pytest.fixture(autouse=True)
def _ask_at_once(monkeypatch: pytest.MonkeyPatch, world: Any) -> None:  # noqa: F811
    """GitHub is asked at every pass, and jobs that were started again are read at once."""
    monkeypatch.setattr(Checks, "POLL_SECONDS", 0)
    monkeypatch.setattr(Checks, "APPEAR_SECONDS", 0)
    monkeypatch.setattr(Checks, "RERUN_SECONDS", 0)
    world.hub.pull_sha = SHA


# --- what they are -----------------------------------------------------------------------


def test_three_tasks_of_the_platforms_own_follow_a_red_check() -> None:
    rerun, read, push = (TASKS[f"github.{name}"] for name in ("rerun", "failed_check", "push"))
    for task in (rerun, read, push):
        assert task.where == "platform" and task.group == "GitHub"
        assert not (task.account or task.writes or task.approval or task.merges)
        assert task.prompt is None
    assert (rerun.outcomes, rerun.publishes, rerun.returns) == (("again", "no"), False, False)
    # Reading a failed check is where a run leaves the platform's own tasks for a sandbox.
    assert (read.outcomes, read.returns, read.produces) == (
        ("read", "behind"),
        True,
        ("failed_check", "conflicts"),
    )
    assert [(p.name, p.default, p.low, p.high) for p in read.params] == [("rounds", 3, 0, 5)]
    assert "No model is asked" in read.summary
    assert (push.publishes, push.adds) == (True, True)
    assert push.needs == ("bundle", "pull_request", "failed_check")
    # Since then a merge followed to staging is left for a sandbox as well, by a bug's flow.
    assert [task.key for task in TASKS.values() if task.returns] == [
        "github.failed_check",
        "github.conflicts",
        "deploy.argocd",
    ]
    assert [task.key for task in TASKS.values() if task.adds] == ["github.push", "github.update"]
    clone = TASKS["workspace.clone"]
    assert clone.params[-1].name == "at" and clone.params[-1].choices == ("branch", "pull_request")
    merge = TASKS["github.merge"]
    assert [(p.name, p.default) for p in merge.params] == [("method", "squash"), ("word", False)]
    # The instruction of the repair forbids what would make a check pass without a repair.
    assert "Do not skip, disable or delete a test or a check" in REPAIR
    assert "do not change the files of the continuous integration" in REPAIR


def test_the_flows_that_fix_or_deliver_repair_what_is_red_and_others_may() -> None:
    for key in ("deliver-issue", "fix-bug", "fix-bug-weighed"):
        flow = BUILTIN[key]
        assert validate.problems(flow) == [], key
        by_id = {node.id: node for node in flow.nodes}
        assert by_id["publish"].next == {"ok": "checks"}
        assert by_id["checks"].next == {
            "passed": "merge",
            "failed": "rerun",
            "merged": "deployed",
            "conflicts": "behind",
        }
        assert by_id["checks"].params == {"minutes": 60, "allow_none": True}
        assert by_id["rerun"].next == {"again": "checks", "no": "failed_check"}
        assert by_id["failed_check"].next == {"read": "restore", "behind": "update"}
        assert by_id["restore"].params == {"at": "pull_request"}
        assert by_id["reread"].params == {"other_than": "repair"}
        assert by_id["push"].next == {"ok": "checks"}
        assert by_id["merge"].params == {"word": True}

    def rules(change: Any) -> set[str]:
        raw = copy.deepcopy(BUILTIN["deliver-issue"].as_dict())
        change({task["id"]: task for task in raw["tasks"]})
        return {problem["rule"] for problem in validate.errors(parse(raw))}

    # Only the task that reads a failed check leads back to a sandbox.
    assert "platform_last" in rules(
        lambda t: t["rerun"].update(next={"again": "checks", "no": "restore"})
    )
    # A repair no other subscription read, or that was not tested, is not added.
    assert "publish_reviewed" in rules(lambda t: t["repair"].update(next={"done": "reverify"}))
    assert "publish_tested" in rules(lambda t: t["reread"].update(next={"pass": "rescan"}))
    assert "publish_scanned" in rules(lambda t: t["reverify"].update(next={"passed": "rebundle"}))
    # A repair that passed all of it is covered by the decision that opened the pull
    # request: a flow may merge it without a word of its own.
    assert rules(lambda t: t["merge"].update({"with": {}})) == set()
    # A clone at the pull request needs one.
    assert rules(lambda t: t["prepare"].update({"with": {"at": "pull_request"}})) == {"needs"}
    assert "setting" in rules(lambda t: t["failed_check"].update({"with": {"rounds": 9}}))


def test_on_paper_a_run_repairs_as_often_as_its_flow_allows() -> None:
    flow = BUILTIN["deliver-issue"]

    def path(found: dict[str, Any]) -> list[str]:
        return [f"{step['task']}:{step['outcome']}" for step in found["steps"]]

    told = {"checks": ["failed", "failed", "passed"], "rerun": ["again", "no"]}
    once = simulate(flow, outcomes=told)
    assert path(once)[9:] == [
        "publish:ok",
        "checks:failed",
        "rerun:again",
        "checks:failed",
        "rerun:no",
        "failed_check:read",
        "restore:ok",
        "reinstall:ok",
        "repair:done",
        "reread:pass",
        "reverify:passed",
        "rescan:ok",
        "rebundle:ok",
        "push:ok",
        "checks:passed",
        "merge:ok",
        "deployed:deployed",
    ]
    assert once["ends"] == {"how": "done", "text": "What was merged runs on staging."}
    assert once["totals"]["agents"] == {"chatgpt": 2, "claude": 2}
    by_task = {step["task"]: step for step in once["steps"]}
    # The repair is read by the other subscription, as the change was.
    assert by_task["repair"]["provider"] != by_task["reread"]["provider"]
    never = simulate(flow, outcomes={"checks": ["failed"] * 9, "rerun": ["no"] * 9})
    assert [step["task"] for step in never["steps"]].count("repair") == REPAIR_ROUNDS
    assert never["ends"] == {
        "how": "failed",
        "text": "GitHub's checks are still red after 3 repairs: the run stops, and the pull "
        "request stays open.",
    }


def test_a_run_given_more_rounds_repairs_what_is_red_as_often() -> None:
    document, wrong, _origin = parts.expand(BUILTIN["deliver-issue"])
    assert not wrong

    def given(rounds: int, start: Any = document) -> Any:
        return amend.apply_one(start, amend.ROUNDS, None, {"rounds": rounds})

    def repairs(flow: Any) -> int:
        return int(flow.node("failed_check").params.get("rounds", REPAIR_ROUNDS))

    assert [repairs(given(rounds)) for rounds in (1, 3, 4, 5)] == [3, 3, 4, 5]
    assert given(5).budgets["rounds"] == 5 and repairs(document) == 3
    # What was given is not taken back by fewer, and the flow it came of holds.
    assert repairs(given(2, given(5))) == 5
    amend.check(document, given(5))
    # On paper it is what a run would do.
    red = simulate(given(5), outcomes={"checks": ["failed"] * 9, "rerun": ["no"] * 9})
    assert [step["task"] for step in red["steps"]].count("repair") == 5
    # A flow that repairs nothing is left at that.
    never = replace(
        document,
        nodes=tuple(
            replace(node, params={"rounds": 0}) if node.id == "failed_check" else node
            for node in document.nodes
        ),
    )
    assert repairs(given(5, never)) == 0


# --- what a failed check said ---------------------------------------------------------------


def test_a_log_is_cut_to_its_failure_and_the_files_it_names() -> None:
    cut = checks_reading.cut(LOG, 6000)
    lines = cut.splitlines()
    # No time before a line and no colour in it; what led up to the failure is kept.
    assert "  AssertionError: expected 3600 to be 60" in lines
    assert lines[-1] == "##[error]Process completed with exit code 1."
    assert "FAIL src/session.test.ts" in lines and "ok 199 passes" in lines
    assert "ok 3 passes" not in lines and len(lines) < 80
    assert (
        checks_reading.cut(LOG, 200).startswith("[…]\n") and len(checks_reading.cut(LOG, 200)) < 210
    )
    # A log that names no failure is known by its end.
    quiet = "\n".join(f"line {n}" for n in range(500))
    assert checks_reading.cut(quiet, 6000).splitlines()[-1] == "line 499"
    assert checks_reading.cut("", 6000) == ""

    read = [
        {
            "name": "unit tests",
            "log": cut + "\n at node_modules/vitest/dist/run.js:9\n see .github/workflows/ci.yml",
            "annotations": [
                {"path": "src/session.ts", "line": 41, "message": "expected 3600 to be 60"},
                {"path": ".github/workflows/ci.yml", "line": 3, "message": "exit code 1"},
            ],
        }
    ]
    # What a check pointed at comes first; files of dependencies and of the workflows not.
    assert checks_reading.files(read) == ["src/session.ts", "src/session.test.ts"]
    told = checks_reading.told(
        77, read, ["src/session.ts"], not_the_changes=False, base="main", left=["lint"]
    )
    assert told.startswith("GitHub's checks failed on pull request #77: unit tests.")
    assert "These fail as well and are not to be repaired in this round: lint." in told
    assert "- src/session.ts:41: expected 3600 to be 60" in told
    assert (
        "The log, cut to the failure:\n" in told
        and "Files the failures name: src/session.ts" in told
    )
    apart = checks_reading.told(77, read, [], not_the_changes=True, base="main", left=[])
    assert "The same checks fail on main without this change" in apart
    unread = checks_reading.told(
        77,
        [{"name": "build", "why": "it is gone"}],
        [],
        not_the_changes=False,
        base="main",
        left=[],
    )
    assert "Its log could not be read: it is gone" in unread
    assert checks_reading.commit_message(
        77, ["unit tests"], not_the_changes=False, base="main"
    ) == ("Repair unit tests\n\nGitHub's checks failed on pull request #77; this repairs them.")
    theirs = checks_reading.commit_message(77, ["build"], not_the_changes=True, base="main")
    assert theirs.splitlines()[0] == "Repair build: red on main as well"
    assert "fail on main without the change of pull request #77" in theirs


def test_a_failure_names_files_the_branch_changed_since() -> None:
    log = (
        "not ok 50 - refusals\n"
        "  location: '/home/runner/work/charts/charts/tests/pools.test.mjs:80:1'\n"
        "  at render (file:///home/runner/work/charts/charts/tests/fixtures/box.mjs:90:3)\n"
        "  see tests/other.test.mjs.snap and README.md"
    )
    moved = [
        "tests/pools.test.mjs",
        "tests/fixtures/box.mjs",
        "tests/other.test.mjs.sn",
        "ests/pools.test.mjs",
        "README.md",
        "src/session.ts",
        ".github/workflows/ci.yml",
        "docs/unnamed.md",
    ]
    read = [{"log": log, "annotations": [{"path": ".github/workflows/ci.yml"}]}]
    # The path of the runner's checkout before a name is no hindrance; part of a name is
    # not that file, and a bare name is too little to go by unless a check points at it.
    assert checks_reading.of_the_base(read, moved) == [
        "tests/pools.test.mjs",
        "tests/fixtures/box.mjs",
    ]
    pointed = [{"log": "", "annotations": [{"path": "README.md"}, {"path": "src/session.ts"}]}]
    assert checks_reading.of_the_base(pointed, moved) == ["README.md", "src/session.ts"]
    assert checks_reading.of_the_base(read, []) == []


@pytest.mark.asyncio
async def test_github_says_which_jobs_failed_runs_them_again_and_takes_a_repair(
    world: Any,  # noqa: F811
) -> None:
    hub, github = world.hub, world.github
    hub.check_runs = [
        _check("build"),
        _check("unit tests", "failure", number=31, run=900, job=5),
        _check("coverage", "failure", number=32),
    ]
    found = await github.checks(REPOSITORY, SHA)
    assert found.failed == ("unit tests", "coverage")
    assert [(job.name, job.check, job.job, job.run) for job in found.jobs] == [
        ("unit tests", 31, 5, 900),
        ("coverage", 32, 0, 0),
    ]
    assert await github.head_of(REPOSITORY, "main") == hub.base_head
    assert hub.tokens[-1]["permissions"] == {"contents": "read"}

    assert await github.rerun_failed(REPOSITORY, [900, 900, 0]) == 1
    assert hub.reran == [900] and hub.tokens[-1]["permissions"] == {"actions": "write"}
    assert await github.rerun_failed(REPOSITORY, []) == 0

    hub.logs[5] = LOG
    assert (await github.job_log(REPOSITORY, 5)).endswith("exit code 1.")
    assert hub.tokens[-1]["permissions"] == {"actions": "read"}
    # The log is fetched from where GitHub says it is, without the app's credentials.
    fetched = [call for call in hub.calls if call[1] == "/job/5"]
    assert fetched == [("GET", "/job/5")]
    with pytest.raises(GitHubAppError, match="not a job"):
        await github.job_log(REPOSITORY, 0)

    hub.annotations[31] = [
        {
            "path": "src/session.ts",
            "start_line": 41,
            "annotation_level": "failure",
            "message": "expected 3600\n to be 60",
        }
    ]
    assert await github.check_annotations(REPOSITORY, 31) == [
        {
            "path": "src/session.ts",
            "line": 41,
            "level": "failure",
            "message": "expected 3600 to be 60",
        }
    ]
    assert await github.check_annotations(REPOSITORY, 0) == []

    # A repair is one commit on top of the pull request; the branch is never forced.
    hub.next_commits = [REPAIRED]
    files = [ChangedFile(path="src/session.ts", mode="100644", content=b"fixed\n")]
    made = await github.push(
        REPOSITORY,
        branch="engineering-control/issue-11-abc",
        parent=SHA,
        message="Repair",
        files=files,
    )
    assert made == REPAIRED
    assert hub.created["commit"]["parents"] == [SHA]
    assert hub.pushed == [
        {"branch": "engineering-control/issue-11-abc", "sha": REPAIRED, "force": False}
    ]
    assert hub.tokens[-1]["permissions"] == {"contents": "write"}
    hub.push_refused = (422, "Update is not a fast forward")
    with pytest.raises(GitHubAppError, match="not a fast forward"):
        await github.push(
            REPOSITORY,
            branch="engineering-control/issue-11-abc",
            parent=SHA,
            message="x",
            files=files,
        )
    with pytest.raises(GitHubAppError, match="no change to push"):
        await github.push(REPOSITORY, branch="b", parent=SHA, message="x", files=[])
    await github.aclose()


# --- a run -----------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_job_that_passes_the_second_time_was_no_failure_of_the_change(world: Any) -> None:  # noqa: F811
    asks_before_merging(world)
    hub = world.hub
    hub.check_runs = [_check("build"), _check("e2e", "failure", number=31, run=900, job=5)]
    hub.after_rerun = [_check("build"), _check("e2e", status="in_progress", conclusion=None)]
    run = await _published(world)
    # Red: the failed jobs were started again, once, and the run waits for them.
    assert hub.reran == [900]
    assert (run["state"], run["outcome"]) == ("running", "checking")
    assert run["detail"] == "Waiting for GitHub's checks on pull request #77: 1 of 2 done."
    assert run["data"]["reran"] == [SHA]
    assert world.fake.pods == {}, "no sandbox runs and no agent is asked"

    hub.check_runs = [_check("build"), _check("e2e")]
    await world.launcher.tick()
    asked = world.run(run["id"])
    assert (asked["state"], asked["outcome"]) == ("waiting", "checks_passed")
    assert asked["detail"] == (
        "All 2 checks of GitHub's passed on pull request #77. Merge it into main, or leave it open."
    )
    assert "repairs" not in asked["data"] and hub.pushed == [] and hub.merged == []
    # The administrator leaves it: the run ends well and nothing is merged.
    world.runs.decide(UUID(run["id"]), "discard")
    assert world.run(run["id"])["detail"] == "Leaving the pull request open."
    await world.launcher.tick()
    left = world.run(run["id"])
    assert (left["state"], left["outcome"]) == ("succeeded", "left_open")
    assert left["detail"].endswith("It is left open, as the administrator said; nothing is merged.")
    assert hub.merged == []
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_check_github_cancelled_is_started_again_and_never_repaired(world: Any) -> None:  # noqa: F811
    asks_before_merging(world)
    hub = world.hub
    stopped = [_check("build"), _check("real-stack", "cancelled", number=31, run=900, job=5)]
    hub.check_runs = stopped
    assert (await world.github.checks(REPOSITORY, SHA)).cancelled_runs == (900,)
    run = await _published(world)
    run_id = UUID(run["id"])
    # Nothing failed: nothing is run again at once, read or repaired. It waits a while.
    assert (run["state"], run["outcome"]) == ("running", "checking")
    assert run["detail"] == (
        "GitHub cancelled 1 of 2 checks on pull request #77: real-stack. Nothing failed; "
        "they are started again in a few minutes."
    )
    assert hub.reran == [] and "repairs" not in run["data"] and "reran" not in run["data"]
    assert world.fake.pods == {}, "no sandbox runs and no agent is asked"
    await world.launcher.tick()
    assert hub.reran == []

    def a_while_later() -> None:
        kept = world.run(run["id"])["data"]["checks"]
        world.runs.merge_data(
            run_id,
            {
                "checks": {
                    **kept,
                    "cancelled_at": time.time() - Checks.CANCELLED_SECONDS - 1,
                    "reran_at": None,
                }
            },
        )

    # After a while its job is started again, and the time for the checks begins anew.
    a_while_later()
    hub.after_rerun = [_check("build"), _check("real-stack", status="queued", conclusion=None)]
    await world.launcher.tick()
    again = world.run(run["id"])
    assert hub.reran == [900]
    assert (again["state"], again["outcome"]) == ("running", "checking")
    assert again["detail"] == (
        "GitHub had cancelled 1 of 2 checks on pull request #77: real-stack. Nothing "
        "failed; they were started again, waiting for them."
    )
    assert again["data"]["checks"]["cancelled_reruns"] == 1
    # Cancelled again, and again: started again as often as is allowed, then said as it
    # is. No agent is asked to repair what did not fail.
    hub.after_rerun = None
    hub.check_runs = stopped
    for times in range(2, Checks.CANCELLED_RERUNS + 1):
        a_while_later()
        await world.launcher.tick()
        assert hub.reran == [900] * times
    a_while_later()
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "checks_failed")
    assert ended["detail"] == (
        "GitHub cancelled 1 of 2 checks on pull request #77: real-stack. Nothing failed. "
        "They were started again 3 times and cancelled each time. There is no failed job "
        "whose log could be read. Pull request #77 stays open; nothing is merged."
    )
    assert hub.reran == [900] * 3 and "repairs" not in ended["data"]
    assert hub.pushed == [] and hub.merged == [] and world.fake.pods == {}
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_cancelled_check_that_passes_when_started_again_lets_the_run_go_on(
    world: Any,  # noqa: F811
) -> None:
    asks_before_merging(world)
    hub = world.hub
    hub.check_runs = [_check("build"), _check("real-stack", "cancelled", number=31, run=900)]
    run = await _published(world)
    kept = world.run(run["id"])["data"]["checks"]
    world.runs.merge_data(UUID(run["id"]), {"checks": {**kept, "cancelled_at": time.time() - 999}})
    hub.after_rerun = [_check("build"), _check("real-stack")]
    await world.launcher.tick()
    assert hub.reran == [900]
    # What GitHub says is not read for a moment after the start; then it passed.
    kept = world.run(run["id"])["data"]["checks"]
    world.runs.merge_data(UUID(run["id"]), {"checks": {**kept, "reran_at": None}})
    await world.launcher.tick()
    asked = world.run(run["id"])
    assert (asked["state"], asked["outcome"]) == ("waiting", "checks_passed")
    assert "repairs" not in asked["data"] and hub.pushed == []
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_red_check_is_read_repaired_on_the_same_pull_request_and_merged_on_a_word(
    world: Any,  # noqa: F811
) -> None:
    asks_before_merging(world)
    hub = world.hub
    red = [_check("build"), _check("unit tests", "failure", number=31, run=900, job=5)]
    hub.check_runs = red
    hub.logs[5] = LOG
    hub.annotations[31] = [{"path": "src/session.ts", "start_line": 41, "message": "expected 60"}]
    run = await _published(world)
    # Run again once, and red again: now it is read, and the run goes on in a sandbox.
    reading = world.run(run["id"])
    assert (reading["state"], reading["outcome"]) == ("running", "check_read")
    assert reading["detail"] == (
        "Read what failed on pull request #77: unit tests. Repair 1 of at most 3."
    )
    assert hub.reran == [900], "the failed jobs are run again once for a commit"
    data = reading["data"]
    assert data["at"] is None and data["repairs"] == [
        {"sha": SHA, "jobs": ["unit tests"], "not_the_changes": False}
    ]
    assert data["failed_check"]["files"] == ["src/session.ts", "src/session.test.ts"]
    assert data["failed_check"]["not_the_changes"] is False
    note = next(note for note in data["notes"] if note["task"] == "failed_check")["text"]
    assert "AssertionError: expected 3600 to be 60" in note and "- src/session.ts:41" in note
    assert reading["steps"][-1]["name"] == "restore"

    # The clone stands at the pull request, on the run's own branch.
    if not world.fake.pods:
        await world.launcher.tick()
    assert SHA in str(world.job()) and reading["data"]["branch"] in str(world.job())
    world.fake.finish(_cloned(SHA))
    await world.launcher.tick()
    cloned = world.run(run["id"])
    assert cloned["data"]["base_sha"] == SHA, "what is collected next is the repair alone"
    assert next(s for s in cloned["steps"] if s["name"] == "restore")["detail"] == (
        f"Cloned {REPOSITORY} at pull request #77 ({SHA[:12]}): the run goes on from there."
    )
    await world.step("reinstall", _cloned(SHA))
    # The agent that repairs is told what failed, as material.
    await world.launcher.tick()
    prompt = world.job()["commands"][0]["stdin"]
    assert "GitHub's checks failed on it" in prompt and "expected 3600 to be 60" in prompt
    world.fake.finish(_implemented())
    await world.launcher.tick()
    for name, log in (
        ("reread", _reviewed()),
        ("reverify", _verified()),
        ("rescan", _verified()),
        (
            "rebundle",
            _log(
                [_ran("bundle", "1 file")],
                artifact={**BUNDLE, "base": SHA, "files": BUNDLE["files"][:1]},
            ),
        ),
    ):
        await world.step(name, log)
    hub.next_commits = [REPAIRED]
    hub.after_push = [_check("build"), _check("unit tests", status="queued", conclusion=None)]
    await world.launcher.tick()
    pushed = world.run(run["id"])
    # One commit on top of the pull request, which says what it repairs; nobody was asked.
    assert hub.pushed == [{"branch": pushed["data"]["branch"], "sha": REPAIRED, "force": False}]
    assert hub.created["commit"]["parents"] == [SHA]
    assert hub.created["commit"]["message"].splitlines()[0] == "Repair unit tests"
    assert pushed["data"]["pull_request"]["sha"] == REPAIRED
    assert pushed["data"]["repairs"][-1]["commit"] == REPAIRED
    assert (pushed["state"], pushed["outcome"]) == ("running", "checking")
    # While GitHub works the run keeps nothing in the cluster.
    assert all(name.startswith("account-") for name in world.fake.claims)

    hub.check_runs = [_check("build"), _check("unit tests")]
    await world.launcher.tick()
    asked = world.run(run["id"])
    assert (asked["state"], asked["outcome"]) == ("waiting", "checks_passed")
    assert hub.merged == []
    world.runs.decide(UUID(run["id"]), "publish")
    await world.launcher.tick()
    done = world.run(run["id"])
    assert (done["state"], done["outcome"]) == ("succeeded", "merged")
    # Merged as it stood when the checks passed it: with the repair.
    assert hub.merged == [{"sha": REPAIRED, "merge_method": "squash"}]
    assert [call for call in hub.calls if call[1].endswith("/pulls")] == [
        ("POST", f"/repos/{REPOSITORY}/pulls")
    ], "the pull request was opened once"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_failure_that_is_not_the_changes_is_repaired_in_a_commit_of_its_own(
    world: Any,  # noqa: F811
) -> None:
    hub = world.hub
    # ``lint`` is red on main as well; ``unit tests`` is red by the change.
    hub.base_check_runs = [_check("build"), _check("lint", "failure", number=40, run=800, job=4)]
    hub.check_runs = [
        _check("lint", "failure", number=41, run=901, job=6),
        _check("unit tests", "failure", number=31, run=900, job=5),
    ]
    hub.logs = {5: LOG, 6: "##[error]src/app.ts:3 Unexpected any"}
    run = await _published(world)
    first = world.run(run["id"])
    # The change's own failure first; the other is named, and left for its own round.
    assert first["data"]["repairs"] == [
        {"sha": SHA, "jobs": ["unit tests"], "not_the_changes": False}
    ]
    assert first["data"]["failed_check"]["left"] == ["lint"]
    assert first["data"]["failed_check"]["on_base"] == ["lint"]
    await _repaired(world)
    second_sha = "2" * 40
    hub.next_commits = [REPAIRED]
    hub.after_push = [_check("lint", "failure", number=42, run=902, job=7), _check("unit tests")]
    hub.logs[7] = hub.logs[6]
    hub.pull_sha = REPAIRED
    # Pushed; red on the new commit, run again once for it, red again, and read.
    await world.launcher.tick()
    assert hub.created["commit"]["message"].splitlines()[0] == "Repair unit tests"
    assert hub.reran == [900, 901, 902]
    second = world.run(run["id"])
    assert second["detail"] == (
        "Read what failed on pull request #77: lint, which fail on main as well. Repair 2 "
        "of at most 3."
    )
    assert second["data"]["repairs"][-1] == {
        "sha": REPAIRED,
        "jobs": ["lint"],
        "not_the_changes": True,
    }
    note = next(n for n in second["data"]["notes"] if n["task"] == "failed_check")["text"]
    assert "The same checks fail on main without this change" in note
    await _repaired(world)
    hub.next_commits = [second_sha]
    hub.after_push = [_check("lint"), _check("unit tests")]
    await world.launcher.tick()
    # Its own commit, and the commit says whose failure it was.
    message = hub.created["commit"]["message"]
    assert message.splitlines()[0] == "Repair lint: red on main as well"
    assert hub.created["commit"]["parents"] == [REPAIRED]
    assert [push["sha"] for push in hub.pushed] == [REPAIRED, second_sha]
    await world.launcher.tick()
    # Green now, and nothing was said for this project: the platform merges it, as it
    # stands with both repairs.
    done = world.run(run["id"])
    assert (done["state"], done["outcome"]) == ("succeeded", "merged")
    assert [repair["commit"] for repair in done["data"]["repairs"]] == [REPAIRED, second_sha]
    assert hub.merged == [{"sha": second_sha, "merge_method": "squash"}]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_run_stops_when_its_repairs_are_used_up_or_nothing_can_be_read(
    world: Any,  # noqa: F811
) -> None:
    hub = world.hub
    hub.check_runs = [_check("unit tests", "failure", number=31, run=900, job=5)]
    hub.logs[5] = LOG
    spent = [{"sha": "9" * 40, "jobs": ["unit tests"], "not_the_changes": False}] * 3
    ended = await _published(world, repairs=spent)
    assert (ended["state"], ended["outcome"]) == ("failed", "checks_failed")
    assert ended["detail"] == (
        "1 of 1 checks of GitHub's failed on pull request #77: unit tests. They were "
        "repaired 3 times, which is as often as the flow allows. Pull request #77 stays "
        "open; nothing is merged."
    )
    assert hub.merged == [] and hub.pushed == []

    # Taken up as it is it ends the same way; given five rounds it goes on to a repair.
    run_id = UUID(ended["id"])
    world.runs.take_up(run_id, by="administrator")
    await world.launcher.tick()
    assert world.run(ended["id"])["detail"] == ended["detail"]
    world.runs.take_up(run_id, by="administrator", held=True)
    world.runs.amend(
        run_id, kind="rounds", step=None, value={"rounds": 5}, by="administrator", why="One left."
    )
    world.runs.resume(run_id, by="administrator")
    for _pass in range(3):
        await world.launcher.tick()
    given = world.run(ended["id"])
    assert given["state"] == "running" and given["steps"][-1]["name"] == "restore"
    world.runs.request_cancel(run_id)
    for _pass in range(2):
        await world.launcher.tick()

    # What another service reports has no job to run again and no log to read.
    hub.check_runs = []
    hub.statuses = [{"context": "coverage", "state": "failure"}]
    other = await _published(world)
    assert (other["state"], other["outcome"]) == ("failed", "checks_failed")
    assert "There is no failed job whose log could be read." in other["detail"]
    assert hub.reran == [900], "nothing of it could be run again"
    await world.github.aclose()


# --- without asking --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_project_may_let_the_platform_publish_and_merge_without_asking(
    world: Any,  # noqa: F811
) -> None:
    settings = WithoutAsking(world.sessions)
    # Where nothing was ever said the platform merges what is green, and asks before it
    # publishes.
    assert settings.of(PROJECT) == {
        "project": PROJECT,
        "publish_unasked": False,
        "merge_unasked": True,
        "amend_unasked": False,
        "follow_unasked": False,
        # What the supervisor may do by itself is off until it is said.
        "work_unasked": False,
        "start_unasked": False,
        "bug_unasked": False,
        "accept_unasked": False,
        "close_unasked": False,
        "set_aside_unasked": False,
        "changed_at": None,
    }
    saved = settings.save(PROJECT, publish_unasked=True, merge_unasked=True)
    assert saved["publish_unasked"] and saved["merge_unasked"] and saved["changed_at"]

    hub = world.hub
    hub.check_runs = [_check("build", status="queued", conclusion=None)]
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    world.accounts_made = True
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await _to_the_decision(world)
    # The reader passed it, the tests and the scan ran: it is published, nobody is asked.
    going = world.run(run["id"])
    assert going["state"] == "running" and going["data"]["decided_at"] == "unasked"
    assert going["data"]["merges"] is True
    await world.launcher.tick()
    published = world.run(run["id"])
    assert (published["state"], published["outcome"]) == ("running", "checking")
    assert (
        "Published when the reader passed it, as this project is set to."
        in (hub.created["pull"]["body"])
    )
    assert world.runs.inbox() == []
    hub.check_runs = [_check("build")]
    await world.launcher.tick()
    done = world.run(run["id"])
    assert (done["state"], done["outcome"]) == ("succeeded", "merged")
    assert hub.merged == [{"sha": SHA, "merge_method": "squash"}]

    # What nothing checked is not merged without a word, whatever the project says.
    hub.check_runs, hub.merged = [], []
    with world.sessions() as session:
        from engineering_control.db.models import BacklogItem

        session.get(BacklogItem, world.item_id).state = "accepted"
        session.commit()
    bare = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await _to_the_decision(world)
    await world.launcher.tick()
    asked = world.run(bare["id"])
    assert (asked["state"], asked["outcome"]) == ("waiting", "checks_passed")
    assert asked["detail"] == (
        "GitHub runs no checks on pull request #77. It is not merged by itself: GitHub ran "
        "no checks on it. Merge it into main, or leave it open."
    )
    assert hub.merged == []

    # It holds for the flows that fix or deliver, for a change that is not in doubt, and
    # for no measurement.
    services = Services(world.runs, None, None, None, without_asking=settings)  # type: ignore[arg-type]
    data = {"project": PROJECT}
    deliver, audit = BUILTIN["deliver-issue"], BUILTIN["audit-code"]
    assert await publishes_unasked(services, deliver, data)
    assert await publishes_unasked(services, BUILTIN["fix-bug-weighed"], data)
    assert not await publishes_unasked(services, audit, data)
    assert not await publishes_unasked(services, deliver, {**data, "measure": True})
    doubted = {**data, "fix_weighing": {"in_doubt": True, "why": ["a passage is missing"]}}
    assert not await publishes_unasked(services, deliver, doubted)
    assert not await publishes_unasked(services, deliver, {"project": "nobody"})
    settings.save(PROJECT, publish_unasked=False, merge_unasked=False)
    assert not await publishes_unasked(services, deliver, data)
    await world.github.aclose()


def test_the_console_sets_what_goes_without_asking_with_the_password(world: Any) -> None:  # noqa: F811
    from fastapi.testclient import TestClient

    from engineering_control.config import Settings
    from engineering_control.dashboard.app import create_app
    from engineering_control.dashboard.repository import DashboardRepository

    password = "correct horse battery staple"  # noqa: S105 - deterministic test fixture
    repository = DashboardRepository(str(world.sessions.kw["bind"].url))
    repository.initialize_password_sync(password)
    client = TestClient(
        create_app(
            settings=Settings(database_url=str(repository.engine.url)),
            repository=repository,
            session_key=b"g" * 48,
        ),
        base_url="https://ade.musematic.ai",
        headers={"Origin": "https://ade.musematic.ai"},
    )
    path = f"/api/dashboard/projects/{PROJECT}/without-asking"
    with client:
        assert client.get(path).status_code == 401
        token = client.get("/login/challenge").json()["csrf_token"]
        client.post("/login", data={"csrf_token": token, "password": password})

        def post(**fields: Any) -> httpx.Response:
            csrf = client.get("/api/dashboard/session").json()["csrf_token"]
            return client.post(path, json={"csrf_token": csrf, **fields})

        assert client.get(path).json()["publish_unasked"] is False
        assert client.get("/api/dashboard/projects/nobody/without-asking").status_code == 404
        # It lets changes reach GitHub without the administrator: not without the password.
        assert post(publish_unasked=True).status_code == 422
        assert post(publish_unasked=True, current_password=password[::-1]).status_code == 403
        assert client.get(path).json()["publish_unasked"] is False
        said = post(publish_unasked=True, current_password=password)
        assert said.status_code == 200
        # Nothing was said of merging: it stays as it stood, which is on.
        assert (said.json()["publish_unasked"], said.json()["merge_unasked"]) == (True, True)
        assert client.get(path).json()["changed_at"]
        # What the supervisor may do by itself is set the same way, each thing by itself,
        # and what is not spoken of stays as it stands.
        assert said.json()["work_unasked"] is False
        said = post(
            publish_unasked=True,
            work_unasked=True,
            close_unasked=True,
            **{"current_password": password},
        )
        assert (said.json()["work_unasked"], said.json()["close_unasked"]) == (True, True)
        assert said.json()["start_unasked"] is False
        said = post(publish_unasked=True, start_unasked=True, current_password=password)
        assert (said.json()["work_unasked"], said.json()["start_unasked"]) == (True, True)


@pytest.mark.asyncio
@pytest.mark.parametrize("volume", ["gone", "there"])
async def test_a_repair_on_a_new_volume_is_given_what_the_run_had_again(
    world: Any,  # noqa: F811
    volume: str,
) -> None:
    """29 December, falcone-serverless #550: the volume of the run was let go while it
    waited for GitHub, and the Rust toolchain with it. The repair was to install the
    project, and cargo was not there: the run ended, saying that it had been added."""
    asks_before_merging(world)
    hub = world.hub
    hub.check_runs = [_check("unit tests", "failure", number=31, run=900, job=5)]
    hub.logs[5] = LOG
    own = {"commands": ["python3 -m pip install pytest==8.4.2"], "title": "pytest"}
    had = [
        *(provide.kept(e, step="provide-8") for e in provide.wanted({"add": "rust, kubectl"})),
        *(provide.kept(e, step="provide-9") for e in provide.wanted(own)),
    ]
    run = await _published(world, provided=had)
    run_id = UUID(run["id"])
    # The step that added the commands of its own is a task of this run's flow.
    world.runs.amend(
        run_id,
        kind=amend.BEFORE,
        step="rebundle",
        value={"id": "provide-9", "task": provide.TASK, "with": own},
        by="administrator",
        why="It leaves the tests out for want of it.",
    )
    if not world.fake.pods:
        await world.launcher.tick()
    look = world.job()["commands"][-1]
    assert (look["name"], look["argv"][:2]) == (provide.LOOK, ["sh", "-c"])
    world.fake.finish(
        _log([_ran("checkout", f"{SHA}\n"), _ran("install 1"), _ran(provide.LOOK, f"{volume}\n")])
    )
    await world.launcher.tick()
    after = world.run(run["id"])
    if volume == "there":
        assert after["steps"][-1]["name"] == "reinstall"
        assert after["data"]["provided"] == had and "provided_before" not in after["data"]
        await world.github.aclose()
        return
    # What installing needs comes first, then the project, then the rest.
    assert after["data"]["provided"] == [] and after["data"]["provided_before"] == had
    first = after["steps"][-1]["name"]
    assert first == "provide-1"
    await world.step(first, _log([_ran("provide folder"), _ran("provide 1.1")]))
    assert [e["key"] for e in world.run(run["id"])["data"]["provided"]] == ["rust"]
    await world.step("reinstall", _cloned(SHA))
    second = world.run(run["id"])["steps"][-1]["name"]
    assert second == "provide-2"
    await world.launcher.tick()
    assert "pytest==8.4.2" in str(world.job())
    world.fake.finish(_log([_ran("provide folder"), _ran("provide 1.1"), _ran("provide 2.1")]))
    await world.launcher.tick()
    given = world.run(run["id"])
    assert [(e["key"], e["title"]) for e in given["data"]["provided"]] == [
        ("rust", "The Rust toolchain"),
        ("kubectl", "kubectl"),
        ("own-1", "pytest"),
    ]
    assert given["steps"][-1]["name"] == "repair"
    made = world.runs.amendments(run_id)["made"]
    assert any("the run had this before its sandbox began anew" in note["why"] for note in made)
    await world.github.aclose()
