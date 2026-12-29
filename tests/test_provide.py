"""What a run lacks is added for that run: a step that shows its sandbox lacks something
the platform knows how to add is taken again after a step that adds it. The image is not
changed; what was added is on the run's volume or stands beside every later step."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID, uuid4

import pytest

from engineering_control.engine import amend, provide, validate
from engineering_control.sandbox import pods
from tests.test_run_amendments import _flow, _pod
from tests.test_sandbox_delivery import (  # noqa: F401 - ``world`` is a fixture
    _implemented,
    _log,
    _prepared,
    _ran,
    world,
)

NO_BROWSER = {
    "decision": "BLOCKED",
    "summary": "Playwright found all 12 cases.",
    "tests": [],
    "blocked_reason": "Chromium unavailable; PR CI runs the browser tests.",
}
ADDED = _log([_ran("provide folder"), _ran("provide 1.1", "Playwright at .bin/playwright\n")])


# --- what is fixed ------------------------------------------------------------------------


def test_a_lack_is_read_from_what_a_step_says_and_from_what_its_commands_print() -> None:
    def keys(**texts: str) -> list[str]:
        return [lack["key"] for lack in provide.lacks(**texts)]

    # An agent that could not do its task says so in its own words.
    assert keys(said="Chromium unavailable; PR CI runs the browser tests.") == [
        "playwright-chromium"
    ]
    assert keys(said="The browser is not installed in this sandbox.") == ["playwright-chromium"]
    assert keys(said="PostgreSQL is not running here, so the suite cannot start.") == ["postgres"]
    # A command that failed shows it in the tool's own.
    launch = "browserType.launch: Executable doesn't exist at /w/.cache/ms-playwright/chromium-1/c"
    assert keys(shown=launch) == ["playwright-chromium"]
    assert keys(shown="Error: connect ECONNREFUSED 127.0.0.1:5432") == ["postgres"]
    assert keys(shown="connect ECONNREFUSED ::1:6379\nECONNREFUSED 127.0.0.1:5432") == [
        "postgres",
        "redis",
    ]
    # What commands print is read for a tool's own words only, not for a sentence.
    assert keys(shown="Chromium unavailable in this test's fixture text") == []
    assert keys(said="The report lacks a deterministic trigger.") == []
    assert keys(said="The browser tests pass; nothing is missing.") == []
    assert provide.lacks(said="Chromium unavailable; x")[0]["sign"] == "Chromium unavailable"


def test_what_is_added_is_named_or_written_and_never_the_platforms_own_settings() -> None:
    entries = provide.wanted(
        {
            "add": "playwright-chromium, redis",
            "commands": ["npm install --prefix /workspace/.provided/node tsx"],
            "environment": "TSX_HOME=/workspace/.provided/node",
            "title": "tsx",
        }
    )
    assert [entry["key"] for entry in entries] == ["playwright-chromium", "redis", "own"]
    job = provide.job(entries)
    assert [command["name"] for command in job["commands"]] == [
        "provide folder",
        "provide 1.1",
        "provide 3.1",
    ]
    # The browser is fetched by the project's own Playwright, onto the run's volume.
    fetch = job["commands"][1]
    assert fetch["argv"][:2] == ["bash", "-c"] and "install chromium" in fetch["argv"][2]
    assert fetch["env"]["PLAYWRIGHT_BROWSERS_PATH"].startswith("/workspace/.provided/")
    assert fetch["cwd"] == "/workspace/repo"
    for wrong, why in (
        ({"add": "docker"}, "not something the platform adds by itself"),
        ({"environment": "PATH=/x"}, "the platform's own to set"),
        ({"environment": "HTTPS_PROXY=http://x"}, "the platform's own to set"),
        ({"environment": "SANDBOX_JOB=x"}, "the platform's own to set"),
        ({"environment": "lower=x"}, "NAME=value"),
        ({}, "names nothing to add"),
    ):
        with pytest.raises(provide.Unknown, match=why):
            provide.wanted(wrong)
    # The hosts its commands fetch from are on the proxy's list.
    from engineering_control.config import Settings

    assert set(provide.HOSTS) <= set(Settings.model_fields["sandbox_egress_hosts"].default)


def test_what_could_not_be_added_is_named_and_not_everything_asked_for_with_it() -> None:
    entries = provide.wanted({"add": "tmp-room, python312, go, rust"})
    names = [command["name"] for command in provide.job(entries)["commands"]]
    go = next(i for i, entry in enumerate(entries, start=1) if entry["key"] == "go")
    assert f"provide {go}.1" in names
    said = provide.failed_of(entries, f"provide {go}.1")
    assert said.startswith("The Go the project asks for could not be added to the sandbox")
    assert "nothing asked for with it was (More room for temporary files, " in said
    assert "The Go the project asks for" not in said.split("nothing asked for")[1]
    # Asked for alone, or a command that is none of theirs: said as before.
    (alone,) = provide.wanted({"add": "rust"})
    assert provide.failed_of([alone], "provide 1.1") == (
        "The Rust toolchain could not be added to the sandbox"
    )
    assert provide.failed_of(entries, "provide folder").startswith(provide.titles(entries))


def test_every_later_step_is_given_what_the_run_was_given() -> None:
    entries = provide.wanted(
        {"add": "playwright-chromium, postgres", "commands": ["true"], "title": "a tool"}
    )
    data = {"provided": [provide.kept(entry, step="reproduce") for entry in entries]}
    given = provide.environment(data)
    assert given["PLAYWRIGHT_BROWSERS_PATH"] == "/workspace/.provided/ms-playwright"
    assert given["PGHOST"] == "127.0.0.1" and given["PATH"].startswith("/workspace/.provided/bin:")
    job = {"commands": [{"name": "a", "argv": ["true"], "env": {"PGHOST": "its-own", "CI": "1"}}]}
    equipped = provide.equip(job, data)["commands"][0]["env"]
    # A command's own settings stand.
    assert equipped["PGHOST"] == "its-own" and equipped["CI"] == "1"
    assert equipped["PGPORT"] == "5432"
    assert provide.equip(job, {}) is job
    assert [service["name"] for service in provide.services(data)] == ["postgres"]
    assert provide.has(data, "postgres") and not provide.has(data, "redis")
    assert len(provide.told(data)) == 3


def test_a_service_stands_beside_the_step_as_unprivileged_as_the_step() -> None:
    data = {
        "provided": [provide.kept(e, step="tests") for e in provide.wanted({"add": "postgres"})]
    }
    pod = pods.step_pod(
        pods.Sandboxes("sandboxes", "image:1", "pull"),
        run_id=uuid4(),
        step="tests",
        position=3,
        attempt=1,
        job={"commands": []},
        egress="none",
        workspace="volume",
        services=provide.services(data),
    )
    spec = pod["spec"]
    (beside,) = spec["initContainers"]
    # Started before the step and kept up while it runs; no part of how the step ended.
    assert beside["restartPolicy"] == "Always" and beside["image"] == "postgres:16"
    assert beside["startupProbe"]["tcpSocket"]["port"] == 5432
    assert beside["securityContext"] == {
        "allowPrivilegeEscalation": False,
        "readOnlyRootFilesystem": True,
        "capabilities": {"drop": ["ALL"]},
    }
    assert set(beside["resources"]["limits"]) == {"cpu", "memory"}
    # Its folders are its own: nothing of the run's volume, the home or an account.
    names = {mount["name"] for mount in beside["volumeMounts"]}
    assert names and all(name.startswith("service-postgres-") for name in names)
    assert names <= {volume["name"] for volume in spec["volumes"]}
    assert [container["name"] for container in spec["containers"]] == [pods.STEP]
    plain = pods.step_pod(
        pods.Sandboxes("sandboxes", "image:1", "pull"),
        run_id=uuid4(),
        step="tests",
        position=3,
        attempt=1,
        job={"commands": []},
        egress="none",
    )
    assert "initContainers" not in plain["spec"]


def test_adding_to_a_sandbox_is_a_change_of_one_run_checked_like_any() -> None:
    flow = _flow("fix-bug-weighed")
    put = {"id": "provide-1", "task": provide.TASK, "with": {"add": "playwright-chromium"}}
    after = amend.apply_one(flow, amend.BEFORE, "reproduce", put)
    assert validate.errors(after) == []
    assert set(after.node("provide-1").next.values()) == {"reproduce"}
    assert amend.words(amend.BEFORE, "reproduce", put) == (
        "Playwright's Chromium is added to the sandbox before reproduce."
    )
    # What a sandbox is given is the supervisor's to decide: what the platform knows by
    # name and what it installs with commands of its own are both added without a word.
    assert amend.beyond(flow, flow, amend.BEFORE, "reproduce", put) is None
    own = {"id": "provide-1", "task": provide.TASK, "with": {"commands": ["npm i -g tsx"]}}
    assert amend.beyond(flow, flow, amend.BEFORE, "reproduce", own) is None
    for wrong in ({"add": "docker"}, {}, {"environment": "PATH=/x"}):
        with pytest.raises(amend.Refused) as refused:
            amend.apply_one(
                flow,
                amend.BEFORE,
                "reproduce",
                {"id": "provide-1", "task": provide.TASK, "with": wrong},
            )
        assert refused.value.rule == "setting"


# --- a run that lacks something -----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_step_that_lacks_a_browser_is_taken_again_with_one(world: Any) -> None:  # noqa: F811
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    run_id = UUID(run["id"])
    await world.step("prepare", _prepared())
    await world.step("implement", _implemented("chatgpt", NO_BROWSER))
    # The run has not ended: a step that adds the browser was put before the one that
    # lacked it, for this run alone, and runs now.
    await world.launcher.tick()
    after = world.run(run["id"])
    assert after["state"] == "running", after["detail"]
    lacked = after["steps"][-2]
    assert (lacked["name"], lacked["state"], lacked["outcome"]) == (
        "implement",
        "succeeded",
        "lacks",
    )
    assert "Its sandbox lacks Playwright's Chromium" in lacked["detail"]
    assert "implement is taken again" in lacked["detail"]
    assert _pod(world) == "provide-1"
    job = world.job()
    assert [command["name"] for command in job["commands"]] == ["provide folder", "provide 1.1"]
    pod = world.fake.only_pod()
    assert pod["metadata"]["labels"]["engineering-control/egress"] == "internet"
    assert pod["metadata"]["labels"].get("engineering-control/account") is None
    (made,) = world.runs.amendments(run_id)["made"]
    assert (made["kind"], made["by"]) == ("before", "supervisor")
    assert made["text"] == "Playwright's Chromium is added to the sandbox before implement."
    assert "A fixed rule, no model asked" in made["why"] and "Chromium unavailable" in made["why"]

    world.fake.finish(ADDED)
    await world.launcher.tick()
    await world.launcher.tick()
    # The step is taken again, in the same round, with what was added and told of it.
    again = world.run(run["id"])
    assert [step["name"] for step in again["steps"]] == [
        "prepare",
        "install",
        "tests",
        "implement",
        "provide-1",
        "implement",
    ]
    assert again["steps"][-2]["outcome"] == "provided"
    assert again["steps"][-1]["input"]["round"] == 1
    assert [entry["key"] for entry in again["data"]["provided"]] == ["playwright-chromium"]
    assert _pod(world) == "implement"
    commands = world.job()["commands"]
    assert all(
        command["env"]["PLAYWRIGHT_BROWSERS_PATH"] == "/workspace/.provided/ms-playwright"
        for command in commands
        if command.get("env")
    )
    assert "the Chromium of the project's own Playwright" in json.dumps(world.job())
    shown = world.runs.amendments(run_id)
    assert [entry["title"] for entry in shown["provided"]] == ["Playwright's Chromium"]
    assert {entry["key"] for entry in shown["can_add"]} == set(provide.CATALOGUE)

    # A step that says the same once more is not given the same again: the run ends as
    # it would have, and says what had been added.
    world.fake.finish(_implemented("chatgpt", NO_BROWSER))
    await world.launcher.tick()
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "blocked")
    assert "Playwright's Chromium had been added to this run's sandbox" in ended["detail"]
    assert world.fake.pods == {}
    await world.github.aclose()


@pytest.mark.asyncio
async def test_tests_that_cannot_reach_a_database_run_again_beside_one(world: Any) -> None:  # noqa: F811
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    for name in ("prepare", "install"):
        await world.launcher.tick()
        assert _pod(world) == name
        world.fake.finish(_prepared())
        await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "tests"
    refused = _log(
        [
            _ran("baseline 1"),
            _ran("baseline 2", exit_code=1, stderr="Error: connect ECONNREFUSED 127.0.0.1:5432"),
        ]
    )
    world.fake.finish(refused)
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "provide-1"
    # A service has no commands to run: the step only makes the folder.
    assert [command["name"] for command in world.job()["commands"]] == ["provide folder"]
    world.fake.finish(_log([_ran("provide folder")]))
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "tests"
    pod = world.fake.only_pod()
    (beside,) = pod["spec"]["initContainers"]
    assert beside["name"] == "service-postgres"
    assert world.job()["commands"][0]["env"]["PGHOST"] == "127.0.0.1"
    # The tests that still fail are the project's own to fail: the run goes on.
    world.fake.finish(refused)
    await world.launcher.tick()
    await world.launcher.tick()
    after = world.run(run["id"])
    assert [step["name"] for step in after["steps"]][-4:] == [
        "tests",
        "provide-1",
        "tests",
        "implement",
    ]
    assert after["state"] == "running"
    await world.github.aclose()


def test_what_a_step_adds_is_found_by_name_in_its_own_commands() -> None:
    """21 December: a step's own check ran the image's python3, not the one it had just
    put in $PROVIDED_BIN."""
    (own,) = provide.wanted({"commands": ["true"], "title": "a tool"})
    (command,) = [c for c in provide.job([own])["commands"] if c["name"] == "provide 1.1"]
    assert command["env"]["PATH"] == f"{provide.BIN}:{provide.IMAGE_PATH}"
    # Folders given by earlier steps stay on the path, after the step's own.
    earlier = {
        "provided": [{**provide.kept(own, step="before"), "path": ["/workspace/.provided/go/bin"]}]
    }
    (equipped,) = [
        c
        for c in provide.equip(provide.job([own]), earlier)["commands"]
        if c["name"] == "provide 1.1"
    ]
    assert equipped["env"]["PATH"] == (
        f"{provide.BIN}:/workspace/.provided/go/bin:{provide.IMAGE_PATH}"
    )
    # Something the platform adds with no folder of its own keeps the path it had.
    (redis,) = provide.wanted({"add": "redis"})
    assert all("PATH" not in c.get("env", {}) for c in provide.job([redis])["commands"])


def test_what_a_step_adds_is_there_for_what_it_adds_after_it() -> None:
    """29 December: the project kept Python 3.12 and a pytest for it. One step added both,
    and the pytest's commands ran the image's python3, which has no pip."""
    entries = provide.wanted(
        {
            "add": "rust, python312",
            "commands": ["python3 -m pip --version"],
            "environment": "CARGO_HOME=/workspace/.provided/elsewhere",
        }
    )
    commands = provide.job(entries)["commands"]
    python = next(entry for entry in entries if entry["key"] == "python312")
    rust = next(entry for entry in entries if entry["key"] == "rust")
    own = commands[-1]["env"]
    folders = own["PATH"].split(":")
    # Its own folder first, then what was added before it, then the image's.
    assert folders[0] == provide.BIN
    assert folders.index(python["path"][0]) < folders.index("/usr/bin")
    assert folders.index(rust["path"][0]) < folders.index("/usr/bin")
    assert own["RUSTUP_HOME"] == rust["env"]["RUSTUP_HOME"]
    # What it sets itself stands.
    assert own["CARGO_HOME"] == "/workspace/.provided/elsewhere"
    # What comes after is not there yet for what comes first.
    assert python["path"][0] not in commands[1]["env"]["PATH"].split(":")
