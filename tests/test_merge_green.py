"""A pull request of the platform's is merged only while it is green, and by the platform.

What the administrator asked for on 4 December 2026, after a pull request the platform
had opened was merged by hand while its checks were red: every flow that opens a pull
request follows GitHub's checks on it, the platform merges it once all is in order, and
what is merged or closed on GitHub meanwhile is seen and said.
"""

from __future__ import annotations

import copy
from typing import Any
from uuid import UUID

import httpx
import pytest

from engineering_control.chat.channel import ChatChannel
from engineering_control.dashboard.without_asking import DEFAULTS, WithoutAsking
from engineering_control.engine import validate
from engineering_control.engine.builtin import BUILTIN
from engineering_control.engine.document import parse
from engineering_control.engine.records import FlowRecords
from engineering_control.engine.tasks import FOLLOWED, TASKS
from engineering_control.sandbox.queues import Budgets, Queues
from engineering_control.supervisor.service import toolbox_from
from tests.test_chat import ADMINISTRATOR, FakeTransport
from tests.test_checks_repair import (  # noqa: F401 - fixtures, one of them for every test
    PROJECT,
    SHA,
    _ask_at_once,
    _check,
    _published,
)
from tests.test_sandbox_delivery import (  # noqa: F401 - ``world`` is a fixture
    REPOSITORY,
    asks_before_merging,
    world,
)

MERGE = "9" * 40
RED = [_check("build"), _check("e2e", "failure", number=31, run=900, job=5)]
GREEN = [_check("build"), _check("e2e")]


def _channel(world: Any) -> tuple[ChatChannel, FakeTransport]:  # noqa: F811
    toolbox = toolbox_from(world.sessions, None)
    transport = FakeTransport()
    channel = ChatChannel(
        world.sessions,
        transport,
        administrator_id=ADMINISTRATOR,
        conversation=toolbox.conversation,
        toolbox=toolbox,
        runs=world.runs,
        queues=Queues(world.sessions, world.runs, Budgets(world.sessions)),
        console_url=None,
        digest_hour=25,
    )
    channel.since()
    return channel, transport


# --- what holds for every flow -----------------------------------------------------------


def test_merging_what_is_green_is_on_where_nothing_was_said() -> None:
    assert DEFAULTS == {
        "publish_unasked": False,
        "merge_unasked": True,
        "amend_unasked": False,
        # Taking a run up by itself may spend on a repair: off until it is said.
        "follow_unasked": False,
        # What the supervisor may do in a project by itself: off until it is said.
        "work_unasked": False,
        "start_unasked": False,
        "bug_unasked": False,
        "accept_unasked": False,
        "close_unasked": False,
        "set_aside_unasked": False,
    }
    merge, checks = TASKS["github.merge"], TASKS["github.checks"]
    assert merge.outcomes == ("ok", "changed", "conflicts")
    assert checks.outcomes == ("passed", "failed", "merged", "conflicts")
    # The platform's own flows that open a pull request: red at the moment of merging
    # leads back to the checks, and a pull request merged meanwhile goes on to staging.
    for key in ("deliver-issue", "fix-bug", "fix-bug-weighed"):
        nodes = {node.id: node for node in BUILTIN[key].nodes}
        assert nodes["publish"].next == {"ok": "checks"}, key
        assert nodes["checks"].next["merged"] == "deployed", key
        assert nodes["merge"].next == {
            "ok": "deployed",
            "changed": "checks",
            "conflicts": "behind",
        }, key
        assert nodes["merge"].params.get("word") is True, key


def test_a_flow_that_opens_a_pull_request_follows_its_checks() -> None:
    for flow in BUILTIN.values():
        assert validate.problems(flow) == [], flow.key
    # A flow that ends at its pull request, as the platform's own did until Q4: nothing
    # would look at the checks, and the pull request would wait to be merged by hand.
    raw = copy.deepcopy(BUILTIN["deliver-issue"].as_dict())
    ids = [task["id"] for task in raw["tasks"]]
    raw["tasks"] = raw["tasks"][: ids.index("publish") + 1]
    raw["tasks"][-1]["next"] = {}
    found = [p for p in validate.errors(parse(raw)) if p["rule"] == "pull_request_followed"]
    assert len(found) == 1 and "Wait for GitHub's checks right after it" in found[0]["text"]
    # The checks right after it are enough: whether it is merged then is the flow's.
    raw["tasks"][-1]["next"] = {"ok": "checks"}
    raw["tasks"].append({"id": "checks", "task": "github.checks", "with": {}, "next": {}})
    assert "pull_request_followed" not in {p["rule"] for p in validate.errors(parse(raw))}


# --- the merge ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_what_is_green_is_merged_by_the_platform_and_nobody_is_asked(world: Any) -> None:  # noqa: F811
    hub = world.hub
    hub.check_runs = [_check("build"), _check("e2e", status="in_progress", conclusion=None)]
    run = await _published(world)
    assert (run["state"], run["outcome"]) == ("running", "checking")
    # The pull request says itself that it is followed, and asks not to be merged by hand.
    assert FOLLOWED in hub.created["pull"]["body"]
    assert "Please do not merge it by hand" in FOLLOWED
    assert hub.merged == []
    await world.launcher.tick()
    assert world.run(run["id"])["outcome"] == "checking" and hub.merged == []

    hub.check_runs = GREEN
    await world.launcher.tick()
    done = world.run(run["id"])
    assert (done["state"], done["outcome"]) == ("succeeded", "merged")
    assert done["detail"].startswith("Pull request #77 is merged into main.")
    assert hub.merged == [{"sha": SHA, "merge_method": "squash"}]
    assert "merged_outside" not in done["data"]["pull_request"]
    assert world.runs.inbox() == [], "nothing waited for a word"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_project_may_be_set_to_ask_first(world: Any) -> None:  # noqa: F811
    asks_before_merging(world)
    assert WithoutAsking(world.sessions).of(PROJECT)["merge_unasked"] is False
    hub = world.hub
    hub.check_runs = GREEN
    run = await _published(world)
    assert (run["state"], run["outcome"]) == ("waiting", "checks_passed")
    assert run["detail"] == (
        "All 2 checks of GitHub's passed on pull request #77. Merge it into main, or leave it open."
    )
    # A word is no pass: red by the time the word comes is not merged.
    hub.check_runs = RED
    world.runs.decide(UUID(run["id"]), "publish")
    await world.launcher.tick()
    after = world.run(run["id"])
    assert hub.merged == [] and after["state"] != "succeeded"
    assert after["data"]["pull_request"].get("merged") is None
    await world.github.aclose()


@pytest.mark.asyncio
async def test_red_at_the_moment_of_merging_is_not_merged_and_goes_back_to_the_checks(
    world: Any,  # noqa: F811
) -> None:
    hub = world.hub
    # Green when the checks are read; a check that was started again has failed by the
    # time the platform would merge.
    hub.check_runs = GREEN
    hub.then_check_runs = [RED]
    hub.after_rerun = [_check("build"), _check("e2e", status="in_progress", conclusion=None)]
    run = await _published(world)
    assert hub.merged == []
    assert (run["state"], run["outcome"]) == ("running", "checking"), run["detail"]
    # Back at the checks: read as red, and its failed jobs started again like any red check.
    assert run["data"]["at"] == "checks" and hub.reran == [900]
    assert run["data"]["pull_request"].get("merged") is None

    # Green again, and still green when it is read once more: merged.
    hub.check_runs = GREEN
    await world.launcher.tick()
    done = world.run(run["id"])
    assert (done["state"], done["outcome"]) == ("succeeded", "merged")
    assert hub.merged == [{"sha": SHA, "merge_method": "squash"}]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_checks_that_run_again_at_the_moment_of_merging_are_waited_for(world: Any) -> None:  # noqa: F811
    hub = world.hub
    hub.check_runs = GREEN
    hub.then_check_runs = [[_check("build"), _check("e2e", status="queued", conclusion=None)]]
    run = await _published(world)
    assert hub.merged == [] and (run["state"], run["outcome"]) == ("running", "checking")
    assert run["detail"] == "Waiting for GitHub's checks on pull request #77: 1 of 2 done."
    await world.github.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stands", "reviews", "why"),
    [
        ({"draft": True}, [], "it is a draft"),
        (
            {},
            [
                {"user": {"login": "ana"}, "state": "APPROVED"},
                {"user": {"login": "luis"}, "state": "CHANGES_REQUESTED"},
                {"user": {"login": "luis"}, "state": "COMMENTED"},
            ],
            "luis asked for changes on GitHub",
        ),
    ],
)
async def test_what_is_not_in_order_waits_for_a_word_though_it_is_green(
    world: Any,  # noqa: F811
    stands: dict[str, Any],
    reviews: list[dict[str, Any]],
    why: str,
) -> None:
    hub = world.hub
    hub.check_runs, hub.pull_state, hub.reviews = GREEN, stands, reviews
    run = await _published(world)
    assert (run["state"], run["outcome"]) == ("waiting", "checks_passed")
    assert run["detail"] == (
        "All 2 checks of GitHub's passed on pull request #77. It is not merged by itself: "
        f"{why}. Merge it into main, or leave it open."
    )
    assert hub.merged == []
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_conflict_waits_for_a_word_where_the_flow_names_no_way_on(world: Any) -> None:  # noqa: F811
    # The platform's own flows bring a pull request in conflict up to date (see
    # ``test_pull_request_update``). A flow that names nothing for it asks, as before.
    raw = copy.deepcopy(BUILTIN["deliver-issue"].as_dict())
    ids = [task["id"] for task in raw["tasks"]]
    update = ids[ids.index("behind") : ids.index("add_update") + 1]
    raw["tasks"] = [task for task in raw["tasks"] if task["id"] not in update]
    for task in raw["tasks"]:
        if task["id"] in ("checks", "merge"):
            del task["next"]["conflicts"]
        if task["id"] == "failed_check":
            del task["next"]["behind"]
    assert validate.problems(parse(raw)) == []
    flows = FlowRecords(world.sessions)
    flows.save_draft("deliver-issue", raw)
    flows.publish("deliver-issue")
    hub = world.hub
    hub.check_runs, hub.pull_state = GREEN, {"mergeable": False}
    hub.base_head, hub.ahead_by = "7" * 40, 6
    run = await _published(world)
    assert (run["state"], run["outcome"]) == ("waiting", "checks_passed")
    assert run["detail"] == (
        "All 2 checks of GitHub's passed on pull request #77. It is not merged by itself: "
        "it conflicts with main. Merge it into main, or leave it open."
    )
    assert hub.merged == [] and hub.pushed == []
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_request_for_changes_that_was_taken_back_stands_in_no_ones_way(world: Any) -> None:  # noqa: F811
    hub = world.hub
    hub.check_runs = GREEN
    hub.reviews = [
        {"user": {"login": "luis"}, "state": "CHANGES_REQUESTED"},
        {"user": {"login": "luis"}, "state": "APPROVED"},
        {"user": {"login": "ana"}, "state": "CHANGES_REQUESTED"},
        {"user": {"login": "ana"}, "state": "DISMISSED"},
    ]
    found = await world.github.pull_state(REPOSITORY, 77)
    assert found.changes_requested == () and found.state == "open"
    run = await _published(world)
    assert (run["state"], run["outcome"]) == ("succeeded", "merged")
    await world.github.aclose()


@pytest.mark.asyncio
async def test_commits_the_platform_did_not_write_are_not_merged(world: Any) -> None:  # noqa: F811
    hub = world.hub
    hub.check_runs = GREEN
    hub.pull_state = {"head": {"sha": "7" * 40}}
    run = await _published(world)
    assert (run["state"], run["outcome"]) == ("failed", "moved")
    assert "holds commits the platform did not write" in run["detail"] and hub.merged == []
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_flow_that_merges_without_a_word_merges_nothing_that_is_not_in_order(
    world: Any,  # noqa: F811
) -> None:
    from tests.test_github_tasks import _merging
    from tests.test_github_tasks import _published as published_by

    hub = world.hub
    hub.check_runs = GREEN
    hub.reviews = [{"user": {"login": "luis"}, "state": "CHANGES_REQUESTED"}]
    run = await published_by(world, _merging())
    assert (run["state"], run["outcome"]) == ("failed", "not_in_order")
    assert run["detail"] == (
        "Pull request #77 is not merged: luis asked for changes on GitHub. It stays open."
    )
    assert hub.merged == []
    await world.github.aclose()


# --- what happens on GitHub meanwhile ----------------------------------------------------


@pytest.mark.asyncio
async def test_a_pull_request_merged_by_hand_while_red_is_seen_and_said_once(world: Any) -> None:  # noqa: F811
    hub = world.hub
    channel, transport = _channel(world)
    hub.check_runs = [_check("build"), _check("e2e", status="in_progress", conclusion=None)]
    run = await _published(world)
    assert (run["state"], run["outcome"]) == ("running", "checking")
    await channel.deliver()
    transport.texts()

    # Somebody merges it on GitHub while a check is red.
    hub.check_runs = RED
    hub.pull_state = {
        "state": "closed",
        "merged": True,
        "merge_commit_sha": MERGE,
        "merged_by": {"login": "andres"},
    }
    await world.launcher.tick()
    seen = world.run(run["id"])
    pull = seen["data"]["pull_request"]
    assert pull["merged"] == MERGE
    assert pull["merged_outside"] == {"by": "andres", "checks": "failed", "red": ["e2e"]}
    # The platform did not merge it, started no job again and repairs nothing on a pull
    # request that is closed; the run goes on to what follows a merge.
    assert hub.merged == [] and hub.reran == []
    assert seen["state"] == "succeeded" and seen["data"]["at"] == "deployed"

    assert await channel.deliver() >= 1
    told = [text for text in transport.texts() if "merged on GitHub" in text]
    assert len(told) == 1
    assert (
        "Pull request #77 of **#11 Signing in fails with an expired cookie** was merged on "
        "GitHub by andres, not by the platform, while checks of GitHub's were red: e2e."
    ) in told[0]
    assert "What it holds is on main now." in told[0]
    # Once: not again at the next pass, and not when the run is touched again.
    world.runs.merge_data(UUID(run["id"]), {"note": "touched"})
    assert not [text for text in (await _texts(channel, transport)) if "merged on GitHub" in text]
    await world.github.aclose()


async def _texts(channel: ChatChannel, transport: FakeTransport) -> list[str]:
    await channel.deliver()
    return transport.texts()


@pytest.mark.asyncio
async def test_one_merged_by_hand_while_green_is_noted_and_nobody_is_alarmed(world: Any) -> None:  # noqa: F811
    asks_before_merging(world)
    hub = world.hub
    channel, transport = _channel(world)
    hub.check_runs = GREEN
    run = await _published(world)
    assert (run["state"], run["outcome"]) == ("waiting", "checks_passed")
    # The administrator merges it on GitHub instead of on the run's page, then says so.
    hub.pull_state = {"state": "closed", "merged": True, "merge_commit_sha": MERGE}
    world.runs.decide(UUID(run["id"]), "publish")
    await world.launcher.tick()
    seen = world.run(run["id"])
    assert seen["data"]["pull_request"]["merged"] == MERGE
    assert seen["data"]["pull_request"]["merged_outside"] == {
        "by": None,
        "checks": "passed",
        "red": [],
    }
    assert hub.merged == [], "what is merged is not merged again"
    assert not [text for text in await _texts(channel, transport) if "merged on GitHub" in text]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_pull_request_closed_on_github_ends_the_run(world: Any) -> None:  # noqa: F811
    hub = world.hub
    hub.check_runs = [_check("build", status="queued", conclusion=None)]
    run = await _published(world)
    hub.pull_state = {"state": "closed", "merged": False}
    hub.check_runs = GREEN
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("cancelled", "closed")
    assert ended["detail"] == (
        "Pull request #77 was closed on GitHub without being merged. The run ends here; "
        "nothing is merged."
    )
    assert hub.merged == []
    await world.github.aclose()


# --- what GitHub itself refuses ----------------------------------------------------------


@pytest.mark.asyncio
async def test_the_rules_of_the_branch_are_read_as_github_keeps_them(world: Any) -> None:  # noqa: F811
    hub, github = world.hub, world.github
    # Neither can be read: nothing is claimed.
    assert (await github.branch_rule(REPOSITORY, "main")).requires is None
    assert hub.tokens[-1]["permissions"] == {"contents": "read"}
    assert hub.revoked[-1] == f"token-{len(hub.tokens)}"
    # A branch nobody protects.
    hub.protection, hub.rules = {}, []
    found = await github.branch_rule(REPOSITORY, "main")
    assert (found.requires, found.checks) == (False, ())
    # Protected, and its checks are not enforced.
    hub.protection = {
        "protection": {
            "enabled": True,
            "required_status_checks": {"enforcement_level": "off", "contexts": ["build"]},
        }
    }
    assert (await github.branch_rule(REPOSITORY, "main")).requires is False
    # Protected with required checks, and a ruleset that names one more.
    hub.protection = {
        "protection": {
            "enabled": True,
            "required_status_checks": {
                "enforcement_level": "non_admins",
                "contexts": ["build"],
                "checks": [{"context": "build", "app_id": 15368}, {"context": "unit tests"}],
            },
        }
    }
    hub.rules = [
        {"type": "pull_request", "parameters": {}},
        {
            "type": "required_status_checks",
            "parameters": {"required_status_checks": [{"context": "e2e"}]},
        },
    ]
    found = await github.branch_rule(REPOSITORY, "main")
    assert (found.requires, found.checks) == (True, ("build", "unit tests", "e2e"))
    assert not [call for call in hub.calls if call[0] not in ("GET", "POST", "DELETE")]
    await github.aclose()


def test_the_card_says_whether_github_stops_a_merge_by_hand(world: Any) -> None:  # noqa: F811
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
            github_app=world.github,
        ),
        base_url="https://ade.musematic.ai",
        headers={"Origin": "https://ade.musematic.ai"},
    )
    path = f"/api/dashboard/projects/{PROJECT}/merge-rule"
    with client:
        assert client.get(path).status_code == 401
        token = client.get("/login/challenge").json()["csrf_token"]
        client.post("/login", data={"csrf_token": token, "password": password})
        assert client.get("/api/dashboard/projects/nobody/merge-rule").status_code == 404
        unknown = client.get(path).json()
        assert (unknown["repository"], unknown["branch"]) == (REPOSITORY, "main")
        assert unknown["requires"] is None
        assert unknown["said"] == "GitHub does not say whether main requires checks to pass."

        world.hub.protection, world.hub.rules = {}, []
        free = client.get(path).json()
        assert free["requires"] is False and free["checks"] == []
        assert "a merge by hand is not stopped" in free["said"]
        assert "require status checks for main in the repository's settings" in free["said"]

        world.hub.rules = [
            {
                "type": "required_status_checks",
                "parameters": {"required_status_checks": [{"context": "build"}]},
            }
        ]
        held = client.get(path).json()
        assert held["requires"] is True and held["checks"] == ["build"]
        assert held["said"].startswith(
            "GitHub refuses to merge into main while one of these checks has not passed: build."
        )

        # The switch itself: on where nothing was said, off with the password, and a
        # form that says nothing of merging leaves it as it stands.
        setting = f"/api/dashboard/projects/{PROJECT}/without-asking"
        assert client.get(setting).json()["merge_unasked"] is True

        def post(**fields: Any) -> httpx.Response:
            csrf = client.get("/api/dashboard/session").json()["csrf_token"]
            return client.post(
                setting, json={"csrf_token": csrf, "current_password": password, **fields}
            )

        assert post(merge_unasked=False).json()["merge_unasked"] is False
        assert post(publish_unasked=False).json()["merge_unasked"] is False
        assert post(merge_unasked=True).json()["merge_unasked"] is True
