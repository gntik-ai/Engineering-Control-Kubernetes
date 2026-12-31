"""A pull request that conflicts with the branch it is for is brought up to date by the
run: that branch is merged in in a sandbox, what both changed an agent resolves and the
other subscription reads, the tests and the scan run, and the merge is added to the pull
request as one commit. Its checks are then waited for again."""

from __future__ import annotations

import base64
import copy
from typing import Any
from uuid import UUID

import pytest

from engineering_control.engine import provide, validate
from engineering_control.engine.builtin import BUILTIN, RESOLVE
from engineering_control.engine.catalogue import TASKS, UPDATE_ROUNDS, UPDATE_ROUNDS_CEILING
from engineering_control.engine.document import parse
from engineering_control.engine.tasks import Checks
from engineering_control.github_app import GitHubAppError
from tests.test_checks_repair import LOG, _check, _cloned, _published
from tests.test_sandbox_delivery import (  # noqa: F401 - ``world`` is a fixture
    BUNDLE,
    REPOSITORY,
    _implemented,
    _log,
    _ran,
    _reviewed,
    _verified,
    world,
)

SHA = "e" * 40
MAIN = "7" * 40
MERGED_IN = "3" * 40
UPDATED = "4" * 40
GREEN = [_check("build"), _check("unit tests")]


@pytest.fixture(autouse=True)
def _ask_at_once(monkeypatch: pytest.MonkeyPatch, world: Any) -> None:  # noqa: F811
    monkeypatch.setattr(Checks, "POLL_SECONDS", 0)
    monkeypatch.setattr(Checks, "APPEAR_SECONDS", 0)
    world.hub.pull_sha = SHA
    world.hub.check_runs = GREEN


def _updated(state: str, *conflicts: str, at: str = SHA) -> str:
    said = [f"onto {MAIN}", f"state {state}"]
    if conflicts:
        said += [f"count {len(conflicts)}", *(f"conflict {path}" for path in conflicts)]
    said.append(f"head {at if state == 'conflicts' else MERGED_IN}")
    return _log([_ran("checkout", f"{at}\n"), _ran("update", "\n".join(said) + "\n")])


def _collected(*, text: bytes = b"resolved\n") -> str:
    """What the pull request changes on top of the branch as it is now."""
    files = [
        {**BUNDLE["files"][0], "content": base64.b64encode(text).decode()},
        BUNDLE["files"][1],
    ]
    artifact = {**BUNDLE, "base": MAIN, "head": MERGED_IN, "files": files}
    return _log([_ran("bundle", "2 files")], artifact=artifact)


async def _in_conflict(world: Any, moved_on: int = 6) -> dict[str, Any]:  # noqa: F811
    """A delivery whose pull request, once published, conflicts with main."""
    hub = world.hub
    hub.pull_state = {"mergeable": False}
    hub.base_head = MAIN
    hub.ahead_by = moved_on
    return await _published(world)


# --- what they are -----------------------------------------------------------------------


def test_three_tasks_bring_a_pull_request_up_to_date() -> None:
    read, update, add = (
        TASKS[key] for key in ("github.conflicts", "workspace.update", "github.update")
    )
    assert (read.where, read.returns, read.outcomes) == ("platform", True, ("read",))
    assert not (read.publishes or read.account or read.merges)
    assert read.defaults() == {"rounds": UPDATE_ROUNDS}
    # In a sandbox, with no agent: it is no agent's change, and it has to be tested,
    # scanned and collected again.
    assert (update.where, update.account, update.writes, update.updates) == (
        "sandbox",
        False,
        False,
        True,
    )
    assert update.outcomes == ("clean", "conflicts")
    assert (add.where, add.publishes, add.adds, add.merges) == ("platform", True, True, False)
    assert "conflicts" in TASKS["github.checks"].outcomes
    assert "conflicts" in TASKS["github.merge"].outcomes


def test_the_flows_that_fix_or_deliver_bring_their_pull_request_up_to_date() -> None:
    for key in ("deliver-issue", "fix-bug", "fix-bug-weighed"):
        flow = BUILTIN[key]
        assert validate.errors(flow) == [], key
        nodes = {node.id: node for node in flow.nodes}
        assert nodes["checks"].next["conflicts"] == "behind" == nodes["merge"].next["conflicts"]
        assert nodes["behind"].task == "github.conflicts"
        assert nodes["update"].next == {"clean": "install_updated", "conflicts": "resolve"}
        assert nodes["resolve"].params["instruction"] == RESOLVE
        # What an agent resolved is read by the other subscription; what merged by
        # itself is not an agent's change. Both are tested, scanned and collected.
        assert nodes["read_resolved"].params["other_than"] == "resolve"
        assert nodes["install_updated"].next == {"ok": "verify_updated"}
        assert nodes["verify_updated"].next["regression"] == "resolve"
        assert nodes["add_update"].task == "github.update"
        assert nodes["add_update"].next == {"ok": "checks"}


def _flow(change: Any) -> Any:
    document = copy.deepcopy(BUILTIN["deliver-issue"].as_dict())
    document["key"] = "tried"
    nodes = {node["id"]: node for node in document["tasks"]}
    change(nodes)
    return parse(document)


def test_what_was_left_in_conflict_is_not_added_unread_and_nothing_untested() -> None:
    def unread(nodes: dict[str, Any]) -> None:
        # The files in conflict go straight to the tests.
        nodes["update"]["next"]["conflicts"] = "install_updated"

    rules = {problem["rule"] for problem in validate.errors(_flow(unread))}
    assert "publish_reviewed" in rules

    def untested(nodes: dict[str, Any]) -> None:
        nodes["install_updated"]["next"]["ok"] = "collect_updated"

    rules = {problem["rule"] for problem in validate.errors(_flow(untested))}
    assert {"collect_after_tests", "publish_tested", "publish_scanned"} <= rules


# --- the run -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_pull_request_in_conflict_is_resolved_read_tested_and_added_as_a_merge(
    world: Any,  # noqa: F811
) -> None:
    hub = world.hub
    run = await _in_conflict(world)
    # Nothing is waited for and nobody is asked: the run goes on in a sandbox.
    reading = world.run(run["id"])
    assert (reading["state"], reading["outcome"]) == ("running", "behind")
    assert reading["detail"] == (
        f"Pull request #77 conflicts with main, which has moved on by 6 commits since "
        f"({MAIN[:12]}). It is brought up to date: update 1 of at most 3."
    )
    data = reading["data"]
    assert data["conflicts"] == {"sha": SHA, "onto": MAIN, "behind": 6}
    assert data["updates"] == [{"sha": SHA, "onto": MAIN}]
    assert reading["steps"][-1]["name"] == "update"
    assert hub.merged == []

    # The sandbox clones at the pull request and merges main in, with one token.
    if not world.fake.pods:
        await world.launcher.tick()
    job = world.job()
    assert [command["name"] for command in job["commands"]][:1] == ["checkout"]
    update = job["commands"][-1]
    assert update["name"] == "update" and update["env"]["BASE"] == "main"
    assert SHA in str(job) and "merge --no-ff --no-commit" in update["argv"][-1]
    world.fake.finish(_updated("conflicts", "src/session.ts", "package.json"))
    await world.launcher.tick()
    conflicted = world.run(run["id"])
    step = next(s for s in conflicted["steps"] if s["name"] == "update")
    assert (step["state"], step["outcome"]) == ("succeeded", "conflicts")
    assert step["detail"] == (
        f"main as it is now ({MAIN[:12]}) and pull request #77 both changed 2 files: "
        "src/session.ts, package.json. They are left with both sides marked, for an "
        "agent to resolve."
    )
    data = conflicted["data"]
    # What is tested, scanned and collected next is the change on top of main as it is.
    assert data["base_sha"] == MAIN
    assert data["update"] == {
        "from": SHA,
        "onto": MAIN,
        "conflicts": ["src/session.ts", "package.json"],
        "count": 2,
    }
    assert data["updates"] == [{"sha": SHA, "onto": MAIN, "conflicts": 2}]

    # The agent that resolves is told which files, as material; the other subscription
    # reads what it left.
    await world.launcher.tick()
    assert world.run(run["id"])["steps"][-1]["name"] == "resolve"
    prompt = world.job()["commands"][0]["stdin"]
    assert "could not be merged: the branch it is for has moved on" in prompt
    assert "- src/session.ts" in prompt and "- package.json" in prompt
    assert "Do not run git merge" in prompt
    world.fake.finish(_implemented())
    await world.launcher.tick()
    await world.step("install_resolved", _cloned(SHA))
    resolver = next(s for s in world.run(run["id"])["steps"] if s["name"] == "resolve")
    await world.launcher.tick()
    reader = world.run(run["id"])["steps"][-1]
    assert reader["name"] == "read_resolved" and reader["provider"] != resolver["provider"]
    world.fake.finish(_reviewed(provider=reader["provider"]))
    await world.launcher.tick()
    for name, log in (
        ("verify_updated", _verified()),
        ("scan_updated", _verified()),
        ("collect_updated", _collected()),
    ):
        await world.step(name, log)
    hub.next_commits = [UPDATED]
    hub.after_push = [_check("build"), _check("unit tests", status="queued", conclusion=None)]
    hub.pull_state = {}
    await world.launcher.tick()
    added = world.run(run["id"])
    # One commit on the pull request: a merge of main into it, whose files are what the
    # pull request changes on top of main.
    assert hub.pushed == [{"branch": added["data"]["branch"], "sha": UPDATED, "force": False}]
    commit = hub.created["commit"]
    assert commit["parents"] == [SHA, MAIN]
    assert ("GET", f"/repos/{REPOSITORY}/git/commits/{MAIN}") in hub.calls
    assert [entry["path"] for entry in hub.created["tree"]["tree"]] == ["src/session.ts", "old.txt"]
    lines = commit["message"].splitlines()
    assert lines[0] == f"Merge main into {added['data']['branch']}"
    assert "- src/session.ts" in lines and "- package.json" in lines
    data = added["data"]
    assert data["pull_request"]["sha"] == UPDATED and data["update"] is None
    assert data["updates"] == [{"sha": SHA, "onto": MAIN, "conflicts": 2, "commit": UPDATED}]
    assert (added["state"], added["outcome"]) == ("running", "checking")
    # While GitHub works the run keeps nothing in the cluster.
    assert all(name.startswith("account-") for name in world.fake.claims)

    # Green on the new commit: merged as it stands then, with the update.
    hub.check_runs = GREEN
    await world.launcher.tick()
    done = world.run(run["id"])
    assert (done["state"], done["outcome"]) == ("succeeded", "merged"), done["detail"]
    assert hub.merged == [{"sha": UPDATED, "merge_method": "squash"}]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_where_nothing_conflicts_no_agent_is_asked(world: Any) -> None:  # noqa: F811
    hub = world.hub
    # GitHub says so only when it is asked to merge: it had not worked it out before.
    hub.merge_refused = (405, "Pull Request has merge conflicts")
    hub.base_head = MAIN
    hub.ahead_by = 1
    run = await _published(world)
    reading = world.run(run["id"])
    assert (reading["state"], reading["outcome"]) == ("running", "behind"), reading["detail"]
    assert "has moved on by 1 commit since" in reading["detail"]
    assert reading["steps"][-1]["name"] == "update"
    hub.merge_refused = None
    if not world.fake.pods:
        await world.launcher.tick()
    world.fake.finish(_updated("clean"))
    await world.launcher.tick()
    merged = world.run(run["id"])
    step = next(s for s in merged["steps"] if s["name"] == "update")
    assert (step["outcome"], step["detail"]) == (
        "merged_in",
        f"main as it is now ({MAIN[:12]}) is merged into pull request #77 ({SHA[:12]}) in "
        "the run's sandbox; nothing conflicted.",
    )
    for name, log in (
        ("install_updated", _cloned(SHA)),
        ("verify_updated", _verified()),
        ("scan_updated", _verified()),
        ("collect_updated", _collected()),
    ):
        await world.step(name, log)
    assert [s["name"] for s in world.run(run["id"])["steps"] if s["provider"]][-1] != "resolve"
    hub.next_commits = [UPDATED]
    await world.launcher.tick()
    added = world.run(run["id"])
    assert hub.created["commit"]["parents"] == [SHA, MAIN]
    assert "Nothing conflicted." in hub.created["commit"]["message"]
    assert added["data"]["pull_request"]["sha"] == UPDATED
    await world.launcher.tick()
    done = world.run(run["id"])
    assert (done["state"], done["outcome"]) == ("succeeded", "merged"), done["detail"]
    assert hub.merged == [{"sha": UPDATED, "merge_method": "squash"}]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_failure_in_what_main_brought_since_merges_main_in_before_a_repair(
    world: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GitHub checks the pull request together with main as it is now. The checkout of a
    repair is the pull request alone, and the agent of falcone-charts #159 answered that
    the failing test was not in it."""
    monkeypatch.setattr(Checks, "RERUN_SECONDS", 0)
    hub = world.hub
    hub.check_runs = [_check("unit tests", "failure", number=31, run=900, job=5)]
    hub.logs[5] = LOG
    hub.base_head = MAIN
    hub.ahead_by = 1
    hub.moved_files = ["docs/elsewhere.md", "src/session.test.ts"]
    run = await _published(world)
    for _ in range(3):
        if world.run(run["id"])["outcome"] != "checking":
            break
        await world.launcher.tick()
    reading = world.run(run["id"])
    assert (reading["state"], reading["outcome"]) == ("running", "behind"), reading["detail"]
    assert reading["detail"] == (
        "What failed on pull request #77 (unit tests) names files main has changed since: "
        "src/session.test.ts. GitHub checks both together, so main is merged into the pull "
        f"request first ({MAIN[:12]}), and what then still fails is repaired."
    )
    assert reading["steps"][-1]["name"] == "update"
    assert "repairs" not in reading["data"], "no repair was made, and none is counted"
    if not world.fake.pods:
        await world.launcher.tick()
    world.fake.finish(_updated("clean"))
    await world.launcher.tick()
    for name, log in (
        ("install_updated", _cloned(SHA)),
        ("verify_updated", _verified()),
        ("scan_updated", _verified()),
        ("collect_updated", _collected()),
    ):
        await world.step(name, log)
    hub.next_commits = [UPDATED]
    await world.launcher.tick()
    assert world.run(run["id"])["data"]["pull_request"]["sha"] == UPDATED

    # It still fails: now an agent repairs it, in a checkout that has main's files. Main
    # is merged in for this once, whatever it brings meanwhile.
    for _ in range(4):
        shown = world.run(run["id"])
        if shown["steps"][-1]["name"] == "restore":
            break
        await world.launcher.tick()
    shown = world.run(run["id"])
    assert shown["steps"][-1]["name"] == "restore", shown["detail"]
    assert len(shown["data"]["repairs"]) == 1
    assert [entry["for"] for entry in shown["data"]["updates"]] == ["checks"]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_file_that_still_carries_gits_marks_stops_the_update(world: Any) -> None:  # noqa: F811
    hub = world.hub
    run = await _in_conflict(world)
    if not world.fake.pods:
        await world.launcher.tick()
    world.fake.finish(_updated("conflicts", "src/session.ts"))
    await world.launcher.tick()
    await world.step("resolve", _implemented())
    await world.step("install_resolved", _cloned(SHA))
    await world.launcher.tick()
    reader = world.run(run["id"])["steps"][-1]
    world.fake.finish(_reviewed(provider=reader["provider"]))
    await world.launcher.tick()
    left = b"<<<<<<< HEAD\nvalue = 2\n=======\nvalue = 3\n>>>>>>> origin/main\n"
    for name, log in (
        ("verify_updated", _verified()),
        ("scan_updated", _verified()),
        ("collect_updated", _collected(text=left)),
    ):
        await world.step(name, log)
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "push_failed")
    assert ended["detail"] == (
        "src/session.ts still carries the marks git left where main and the pull request "
        "met: the conflict is not resolved, and nothing is added. Pull request #77 stays "
        "open; nothing is merged."
    )
    assert hub.pushed == [] and hub.merged == []
    await world.github.aclose()


@pytest.mark.asyncio
async def test_an_answer_from_before_the_push_is_no_conflict(world: Any) -> None:  # noqa: F811
    # Just after a push GitHub can still say what it worked out for the commit before. The
    # pull request holds all of main, so nothing is brought up to date; its checks count.
    hub = world.hub
    run = await _in_conflict(world, moved_on=0)
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("succeeded", "merged"), ended["detail"]
    assert "behind" not in [step["name"] for step in ended["steps"]]
    assert hub.pushed == [] and len(hub.merged) == 1
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_conflict_stands_where_how_far_main_moved_on_cannot_be_read(
    world: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def unread(*_: Any, **__: Any) -> int:
        raise GitHubAppError("GitHub is down")

    monkeypatch.setattr(world.github, "ahead", unread)
    run = await _in_conflict(world)
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "conflicts"), ended["detail"]
    assert world.hub.merged == []
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_run_updates_as_often_as_its_flow_allows_and_no_more(world: Any) -> None:  # noqa: F811
    hub = world.hub
    hub.pull_state = {"mergeable": False}
    hub.base_head, hub.ahead_by = MAIN, 6
    earlier = [{"sha": str(n) * 40, "onto": MAIN, "commit": str(n) * 40} for n in range(3)]
    run = await _published(world, updates=earlier)
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "conflicts")
    assert ended["detail"] == (
        "Pull request #77 conflicts with main. It was brought up to date 3 times, which "
        "is as often as the flow allows. Pull request #77 stays open; nothing is merged."
    )
    assert hub.merged == [] and hub.pushed == []
    # Taken up by the platform itself it would end the same way.
    world.runs.take_up(UUID(run["id"]), by="platform")
    await world.launcher.tick()
    again = world.run(run["id"])
    assert (again["state"], again["outcome"]) == ("failed", "conflicts"), again["detail"]
    # Taken up by hand it has one more, and only one.
    hub.ahead_by = 6
    taken = world.runs.take_up(UUID(run["id"]), by="administrator")
    assert taken["detail"] == (
        "Taken up again at checks by the administrator. Its pull request may be brought up "
        "to date once more."
    )
    await world.launcher.tick()
    going = world.run(run["id"])
    assert (going["state"], going["outcome"]) == ("running", "behind"), going["detail"]
    assert "update 4 of at most 4." in going["detail"]
    assert going["steps"][-1]["name"] == "update"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_run_at_the_most_updates_has_none_more_however_it_is_taken_up(
    world: Any,  # noqa: F811
) -> None:
    hub = world.hub
    hub.pull_state = {"mergeable": False}
    hub.base_head, hub.ahead_by = MAIN, 6
    earlier = [{"sha": str(n) * 40, "onto": MAIN} for n in range(UPDATE_ROUNDS_CEILING)]
    run = await _published(world, updates=earlier)
    taken = world.runs.take_up(UUID(run["id"]), by="administrator")
    assert taken["detail"] == "Taken up again at checks by the administrator."
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "conflicts"), ended["detail"]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_pull_request_that_holds_the_branch_already_ends_the_run(world: Any) -> None:  # noqa: F811
    run = await _in_conflict(world, moved_on=1)
    if not world.fake.pods:
        await world.launcher.tick()
    said = f"onto {MAIN}\nstate current\n"
    world.fake.finish(_log([_ran("checkout", f"{SHA}\n"), _ran("update", said)]))
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "not_behind")
    assert "already holds main as it is now" in ended["detail"]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_who_resolves_a_conflict_on_a_new_volume_has_what_the_run_had(
    world: Any,  # noqa: F811
) -> None:
    """The volume was let go while the run waited for GitHub: the toolchain is there again
    before the agent that resolves the conflict, which comes before the project is
    installed."""
    had = [provide.kept(e, step="provide-9") for e in provide.wanted({"add": "rust"})]
    hub = world.hub
    hub.pull_state = {"mergeable": False}
    hub.base_head = MAIN
    hub.ahead_by = 6
    run = await _published(world, provided=had)
    if not world.fake.pods:
        await world.launcher.tick()
    assert world.job()["commands"][-1]["name"] == provide.LOOK
    lines = [
        f"onto {MAIN}",
        "state conflicts",
        "count 1",
        "conflict src/session.ts",
        f"head {SHA}",
    ]
    world.fake.finish(
        _log(
            [
                _ran("checkout", f"{SHA}\n"),
                _ran("update", "\n".join(lines) + "\n"),
                _ran(provide.LOOK, "gone\n"),
            ]
        )
    )
    await world.launcher.tick()
    first = world.run(run["id"])["steps"][-1]["name"]
    assert first == "provide-1"
    await world.step(first, _log([_ran("provide folder"), _ran("provide 1.1")]))
    after = world.run(run["id"])
    assert after["steps"][-1]["name"] == "resolve"
    assert [entry["key"] for entry in after["data"]["provided"]] == ["rust"]
    await world.github.aclose()
