"""A toolchain the project's own commands start and the sandbox image does not hold is
added to the run before the project is installed, by a fixed rule; a command that could
not be started shows the same lack when the rule did not see it coming. What the
supervisor installs with commands of its own is its to decide, and the project keeps it."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import pytest

from engineering_control.config import Settings
from engineering_control.dashboard.sandbox_additions import SandboxAdditions
from engineering_control.db.models import ProjectRecord
from engineering_control.engine import provide
from engineering_control.sandbox.runs import commands_of_project
from engineering_control.supervisor import standing
from engineering_control.supervisor.service import toolbox_from
from tests.test_run_amendments import _pod
from tests.test_sandbox_delivery import (  # noqa: F401 - ``world`` is a fixture
    _log,
    _prepared,
    _ran,
    world,
)

NO_CARGO = "could not start: [Errno 2] No such file or directory: 'cargo'"
ADDED = _log([_ran("provide folder"), _ran("provide 1.1", "cargo 1.100.1\n")])
CARGO = {"argv": ["cargo", "fetch", "--locked"], "cwd": ".", "timeout": 600, "description": ""}


def test_rust_and_a_newer_go_are_things_the_platform_adds_by_itself() -> None:
    def keys(**given: str) -> list[str]:
        return [lack["key"] for lack in provide.lacks(**given)]

    assert keys(shown=NO_CARGO) == ["rust"]
    assert keys(shown="bash: line 1: cargo: command not found") == ["rust"]
    assert keys(said="cargo is not installed in this sandbox") == ["rust"]
    newer = "go: go.mod requires go >= 1.27 (running go 1.26.11; GOTOOLCHAIN=local)"
    assert keys(shown=newer) == ["go"]
    # A script written for a newer python3 than the system's shows it in tarfile's words.
    older = "TypeError: TarFile.extractall() got an unexpected keyword argument 'filter'"
    assert keys(shown=older) == ["python312"]
    assert keys(said="Python 3.12 is required by the probe and is not installed") == ["python312"]
    assert keys(shown="TypeError: extractall() takes 2 positional arguments") == []
    # A registry that is not reached is no missing toolchain.
    assert keys(shown="error: failed to get `serde` as a dependency: cargo registry") == []
    assert keys(said="pnpm install failed because the registry is not available") == []
    rust = provide.CATALOGUE["rust"]
    assert rust.first and rust.path == ("/workspace/.provided/rust/cargo/bin",)
    (script,) = rust.commands
    assert script[:2] == ("bash", "-c") and "rust-toolchain.toml" in script[2]
    assert "https://static.rust-lang.org/rustup/dist/" in script[2]
    assert provide.CATALOGUE["go"].env == {"GOTOOLCHAIN": "auto"}
    # Where they are fetched from is on the proxy's list.
    assert "static.rust-lang.org" in provide.HOSTS
    assert set(provide.HOSTS) <= set(Settings.model_fields["sandbox_egress_hosts"].default)
    # Later steps find cargo by name, and the toolchain where it was put.
    given = provide.environment([provide.kept(provide.wanted({"add": "rust"})[0], step="p")])
    assert given["PATH"].startswith("/workspace/.provided/rust/cargo/bin:")
    assert given["CARGO_HOME"] == "/workspace/.provided/rust/cargo"
    # A client that starts its commands in a login shell finds them too: the step's home
    # puts the folders in front again after the system's profile has set the path anew.
    data = {"provided": [provide.kept(provide.wanted({"add": "rust"})[0], step="p")]}
    equipped = provide.equip({"commands": [{"name": "agent", "argv": ["codex"]}]}, data)
    assert equipped["commands"][0]["env"]["PATH"].startswith("/workspace/.provided/rust/cargo/bin:")
    assert equipped["files"] == [
        {
            "path": f"/home/agent/{name}",
            "content": 'export PATH="/workspace/.provided/rust/cargo/bin:$PATH"\n',
        }
        for name in (".bash_profile", ".profile")
    ]
    # What adds no folder leaves the home alone.
    only = {"provided": [provide.kept(provide.wanted({"add": "go"})[0], step="p")]}
    assert "files" not in provide.equip({"commands": [{"name": "agent", "argv": ["x"]}]}, only)
    # python3 is the newer one from then on, found before the system's.
    newer_python = provide.CATALOGUE["python312"]
    assert not newer_python.first and "python3.12" in newer_python.commands[0][2]
    given = provide.environment([provide.kept(provide.wanted({"add": "python312"})[0], step="p")])
    assert given["PATH"].startswith("/workspace/.provided/python/bin:")


def test_what_a_project_needs_is_read_from_the_commands_it_installs_and_tests_with() -> None:
    def needed(*argv: list[str]) -> list[str]:
        commands = [{"argv": words} for words in argv]
        return [
            lack["key"] for lack in provide.needed({"prepare": commands[:1], "tests": commands[1:]})
        ]

    assert needed(["cargo", "fetch", "--locked"], ["go", "vet", "./..."]) == ["rust"]
    assert needed(["pnpm", "install"], ["/usr/local/bin/rustfmt", "--check"]) == ["rust"]
    assert needed(["pnpm", "install"], ["pnpm", "test"]) == []
    assert provide.needed(None) == [] and provide.needed({"prepare": "cargo"}) == []
    assert provide.first_of(["playwright-chromium", "rust", "go", "docker"]) == ["rust", "go"]


@pytest.mark.asyncio
async def test_a_project_whose_commands_start_cargo_is_given_rust_before_it_is_installed(
    world: Any,  # noqa: F811
) -> None:
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    toolchain = {**world.toolchain, "prepare": [*world.toolchain["prepare"], CARGO]}
    run = world.runs.start_delivery(world.item_id, toolchain=toolchain)
    await world.launcher.tick()
    assert _pod(world) == "prepare"
    world.fake.finish(_prepared())
    await world.launcher.tick()
    await world.launcher.tick()
    # No step had to fail for it: the step that adds Rust stands before the installation.
    assert _pod(world) == "provide-1"
    cloned = world.run(run["id"])["steps"][0]
    assert "Before install, The Rust toolchain is added to this run's sandbox" in cloned["detail"]
    job = world.job()
    assert [command["name"] for command in job["commands"]] == ["provide folder", "provide 1.1"]
    assert job["commands"][1]["argv"][:2] == ["bash", "-c"]
    pod = world.fake.only_pod()
    assert pod["metadata"]["labels"]["engineering-control/egress"] == "internet"
    (made,) = world.runs.amendments(UUID(run["id"]))["made"]
    assert made["by"] == "supervisor"
    assert made["text"] == "The Rust toolchain is added to the sandbox before install."
    assert "the project's own commands start cargo" in made["why"]
    world.fake.finish(ADDED)
    await world.launcher.tick()
    await world.launcher.tick()
    # The installation then finds cargo by name, on the run's own volume.
    assert _pod(world) == "install"
    command = world.job()["commands"][-1]
    assert command["argv"] == ["cargo", "fetch", "--locked"]
    assert command["env"]["PATH"].startswith("/workspace/.provided/rust/cargo/bin:")
    assert command["env"]["RUSTUP_HOME"] == "/workspace/.provided/rust/rustup"
    # The project keeps it, and its next run is given it at the same place once.
    (kept,) = SandboxAdditions(world.sessions).of("falcone-workflow")["kept"]
    assert (kept["key"], kept["by"]) == ("rust", "supervisor")
    world.fake.finish(_prepared())
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "tests"
    names = [step["name"] for step in world.run(run["id"])["steps"]]
    assert names == ["prepare", "provide-1", "install", "tests"]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_an_installation_that_could_not_start_cargo_is_taken_again_with_rust(
    world: Any,  # noqa: F811
) -> None:
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    # The project's commands do not name cargo: a script of its own starts it.
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.launcher.tick()
    world.fake.finish(_prepared())
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "install"
    world.fake.finish(_log([_ran("install 1", exit_code=127, stderr=NO_CARGO)]))
    await world.launcher.tick()
    await world.launcher.tick()
    after = world.run(run["id"])
    assert after["state"] == "running", after["detail"]
    assert _pod(world) == "provide-1"
    lacked = after["steps"][-2]
    assert (lacked["name"], lacked["outcome"]) == ("install", "lacks")
    assert "Its sandbox lacks The Rust toolchain" in lacked["detail"]
    world.fake.finish(ADDED)
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "install"
    names = [step["name"] for step in world.run(run["id"])["steps"]]
    assert names == ["prepare", "install", "provide-1", "install"]
    # Its next run is given Rust before its installation: the project keeps it.
    with world.sessions.begin() as session:
        project = session.query(ProjectRecord).filter_by(name="falcone-workflow").one()
        assert commands_of_project(project, {"prepare": []})["additions"] == ["rust"]
    await world.github.aclose()


FULL = 'Usage of EmptyDir volume "tmp" exceeds the limit "4Gi". '
ROOM = _log([_ran("provide folder")])


def _evict(world: Any) -> None:  # noqa: F811
    """The cluster ends the step's pod because its /tmp is full: no result is left."""
    pod = world.fake.only_pod()
    pod["status"] = {"phase": "Failed", "reason": "Evicted", "message": FULL}
    world.fake.logs[pod["metadata"]["name"]] = "Compiling falcone-serverless-worker\n"


def _tmp(world: Any) -> str:  # noqa: F811
    volumes = world.fake.only_pod()["spec"]["volumes"]
    return str(next(v for v in volumes if v["name"] == "tmp")["emptyDir"]["sizeLimit"])


def test_more_room_for_temporary_files_is_something_the_platform_adds() -> None:
    assert [lack["key"] for lack in provide.lacks(shown=FULL)] == ["tmp-room"]
    # Another volume of the step that is full is not this.
    other = 'Usage of EmptyDir volume "home" exceeds the limit "2Gi". '
    assert provide.lacks(shown=other) == []
    (entry,) = provide.wanted({"add": "tmp-room"})
    assert entry["commands"] == [] and entry["tmp"] == "12Gi"
    given = [provide.kept(entry, step="provide-1")]
    assert provide.room(given) == "12Gi"
    assert provide.room([]) is None and provide.room({"provided": [{"key": "rust"}]}) is None
    assert "may hold 12Gi" in provide.told(given)[0]
    # What a failed step's own words show is what a run is given first as it is taken up.
    assert provide.first_shown(FULL, {}) == {"add": "tmp-room", "keep": True}
    assert provide.first_shown(FULL, {"provided": given}) is None
    assert provide.first_shown(f"Installing the project failed: {NO_CARGO}", {}) == {
        "add": "rust",
        "keep": True,
    }
    assert provide.first_shown("The implementer could not resolve the issue.", {}) is None


@pytest.mark.asyncio
async def test_a_step_the_cluster_ended_for_a_full_tmp_is_taken_again_with_more_room(
    world: Any,  # noqa: F811
) -> None:
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.launcher.tick()
    world.fake.finish(_prepared())
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "install"
    assert _tmp(world) == "4Gi"
    _evict(world)
    await world.launcher.tick()
    await world.launcher.tick()
    after = world.run(run["id"])
    assert after["state"] == "running", after["detail"]
    assert _pod(world) == "provide-1"
    lacked = after["steps"][-2]
    assert (lacked["name"], lacked["outcome"]) == ("install", "lacks")
    assert FULL.strip() in lacked["detail"]
    assert "Its sandbox lacks More room for temporary files" in lacked["detail"]
    (made,) = world.runs.amendments(UUID(run["id"]))["made"]
    assert "A fixed rule, no model asked" in made["why"]
    # Nothing is fetched for it: the step that adds it only says so.
    assert [command["name"] for command in world.job()["commands"]] == ["provide folder"]
    world.fake.finish(ROOM)
    await world.launcher.tick()
    await world.launcher.tick()
    # The step is taken again, in a pod whose /tmp may hold three times as much.
    assert _pod(world) == "install"
    assert _tmp(world) == "12Gi"
    with world.sessions.begin() as session:
        project = session.query(ProjectRecord).filter_by(name="falcone-workflow").one()
        assert commands_of_project(project, {"prepare": []})["additions"] == ["tmp-room"]
    # Full again, with the room it was given: that is said, and nothing more is added.
    _evict(world)
    await world.launcher.tick()
    await world.launcher.tick()
    failed = world.run(run["id"])
    assert failed["state"] == "failed"
    assert FULL.strip() in failed["detail"]
    assert "More room for temporary files had been added" in failed["detail"]
    names = [step["name"] for step in failed["steps"]]
    assert names == ["prepare", "install", "provide-1", "install"]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_what_the_supervisor_installs_itself_does_not_wait_and_the_project_keeps_it(
    world: Any,  # noqa: F811
) -> None:
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.launcher.tick()
    world.fake.finish(_prepared())
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "install"
    no_just = "could not start: [Errno 2] No such file or directory: 'just'"
    world.fake.finish(_log([_ran("install 1", exit_code=127, stderr=no_just)]))
    await world.launcher.tick()
    await world.launcher.tick()
    failed = world.run(run["id"])
    assert (failed["state"], failed["outcome"]) == ("failed", "install_failed")
    toolbox = toolbox_from(world.sessions, None)
    asked = {
        "run": run["id"],
        "reason": "The project's scripts start just, which the image does not hold.",
        "confidence": "high",
        "commands": ["npm install --global --prefix /workspace/.provided just-install@2.0.2"],
        "environment": "JUST_UNSTABLE=1",
        "title": "just, the command runner",
    }
    # Its own commands are its own to decide: nothing waits for the administrator.
    intent = toolbox._intent("take_up_run", asked)
    assert intent.confirm is None
    assert intent.summary.endswith("just, the command runner is added to its sandbox first.")
    done = toolbox._perform("take_up_run", asked)
    assert done["state"] == "running" and done["at"] == "install"
    await world.launcher.tick()
    assert _pod(world) == "provide-1"
    own = world.job()["commands"][-1]
    assert own["argv"][:3] == ["npm", "install", "--global"]
    world.fake.finish(_log([_ran("provide folder"), _ran("provide 1.1")]))
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "install"
    assert world.job()["commands"][-1]["env"]["JUST_UNSTABLE"] == "1"
    # The project keeps the commands as they were written, to be run before the
    # installation, and the administrator sees them and can take them away.
    additions = SandboxAdditions(world.sessions)
    (kept,) = additions.of("falcone-workflow")["kept"]
    assert kept["title"] == "just, the command runner" and kept["by"] == "supervisor"
    assert kept["adds"].startswith("Before the installation: npm install --global")
    assert provide.OWN.fullmatch(kept["key"])
    world.fake.finish(_prepared())
    await world.launcher.tick()

    # The next run of the project is told of them, to run them before its installation.
    with world.sessions.begin() as session:
        project = session.query(ProjectRecord).filter_by(name="falcone-workflow").one()
        (written,) = commands_of_project(project, {"prepare": []})["own_additions"]
    assert written["first"] and written["commands"] == asked["commands"]
    settings = provide.own_settings([written])
    assert settings["kept"] == kept["key"] and settings["environment"] == "JUST_UNSTABLE=1"
    (entry,) = [e for e in provide.wanted(settings) if e["own"]]
    assert provide.own_given([provide.kept(entry, step="provide-1")]) == {kept["key"]}
    assert additions.remove("falcone-workflow", kept["key"])["kept"] == []
    await world.github.aclose()


def test_a_project_the_supervisor_paused_itself_is_put_before_it_again(world: Any) -> None:  # noqa: F811
    from datetime import UTC, datetime

    from engineering_control.dashboard.without_asking import WithoutAsking

    WithoutAsking(world.sessions).save(
        "falcone-workflow", publish_unasked=False, merge_unasked=None, work_unasked=True
    )
    now = datetime.now(UTC)
    with world.sessions.begin() as session:
        project = session.query(ProjectRecord).filter_by(name="falcone-workflow").one()
        quiet = standing.survey(session, project, now)
        assert quiet["project_paused"] is None
        assert "the project it paused stands" not in standing.calls_for(quiet, now)
        project.paused_at, project.paused_by = now, "supervisor"
        project.pause_reason = "cargo is not installed"
        session.flush()
        read = standing.survey(session, project, now)
        assert read["project_paused"]["reason"] == "cargo is not installed"
        assert "the project it paused stands" in standing.calls_for(read, now)
        assert standing.signature(read) != standing.signature(quiet)
        assert [incident.project_id for incident in standing.Standing().due(session, now)] == [
            project.id
        ]
        # What the administrator paused is theirs: no turn is given for it.
        project.paused_by = "administrator"
        session.flush()
        theirs = standing.survey(session, project, now)
        assert "the project it paused stands" not in standing.calls_for(theirs, now)
        assert standing.Standing().due(session, now) == []


def test_a_stored_skill_for_trouble_that_was_never_changed_reads_as_the_present_one() -> None:
    from engineering_control.supervisor import definition

    present = next(s for s in definition.DEFAULT_SKILLS if s["key"] == "handle-trouble")
    assert "What a sandbox lacks is yours to install" in present["body"]
    formers = definition.FORMER_BODIES["handle-trouble"]
    assert len(formers) == 2 and present["body"] not in formers
    for former in formers:
        (read,) = definition.current_skills([{"key": "handle-trouble", "body": former}])
        assert read["body"] == present["body"]
    # One the administrator wrote stays as written.
    (own,) = definition.current_skills([{"key": "handle-trouble", "body": "Ask me first."}])
    assert own["body"] == "Ask me first."


@pytest.mark.asyncio
async def test_what_the_project_keeps_is_given_before_a_step_the_supervisor_put_there(
    world: Any,  # noqa: F811
) -> None:
    """Read on live on 14 December: the supervisor put a PostgreSQL before the tests of a
    run as it began, and the run was not given the kubectl its project keeps, because the
    step after the installation was one that adds to the sandbox already."""
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    toolchain = {**world.toolchain, "additions": ["kubectl", "postgres"]}
    run = world.runs.start_delivery(world.item_id, toolchain=toolchain)
    put = {
        "id": "provide-postgres",
        "task": provide.TASK,
        "with": {"add": "postgres", "environment": "FW_TEST_NAMESPACE_MODE=shared"},
    }
    world.runs.amend(
        UUID(run["id"]),
        kind="before",
        step="tests",
        value=put,
        by="supervisor",
        why="The engine's persistence suite needs a database beside it.",
    )
    await world.launcher.tick()
    world.fake.finish(_prepared())
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "install"
    world.fake.finish(_log([_ran("install 1")]))
    await world.launcher.tick()
    await world.launcher.tick()
    # kubectl is added first; PostgreSQL is the supervisor's step's to add, not twice.
    assert _pod(world) == "provide-1"
    installed = world.run(run["id"])["steps"][-2]
    assert "Before provide-postgres, kubectl is added to this run's sandbox" in installed["detail"]
    made = world.runs.amendments(UUID(run["id"]))["made"]
    assert made[-1]["text"] == "kubectl is added to the sandbox before provide-postgres."
    world.fake.finish(_log([_ran("provide folder"), _ran("provide 1.1")]))
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "provide-postgres"
    world.fake.finish(_log([_ran("provide folder")]))
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "tests"
    names = [step["name"] for step in world.run(run["id"])["steps"]]
    assert names == ["prepare", "install", "provide-1", "provide-postgres", "tests"]
    assert world.job()["commands"][-1]["env"]["PATH"].startswith("/workspace/.provided/kubectl/bin")
    await world.github.aclose()


def _out_of_memory(world: Any) -> None:  # noqa: F811
    """The cluster kills the step for its memory: the pod itself says nothing of it."""
    pod = world.fake.only_pod()
    killed = {"name": "step", "state": {"terminated": {"reason": "OOMKilled", "exitCode": 137}}}
    pod["status"] = {"phase": "Failed", "containerStatuses": [killed]}
    world.fake.logs[pod["metadata"]["name"]] = "vite build\n"


@pytest.mark.asyncio
async def test_an_agent_ended_for_its_memory_is_taken_again_once_and_told(
    world: Any,  # noqa: F811
) -> None:
    # On 25 December two makers were ended this way within an hour, and all the run said
    # was that the sandbox had ended without a result.
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.step("prepare", _prepared())
    await world.launcher.tick()
    assert _pod(world) == "implement"
    _out_of_memory(world)
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "provide-1", world.run(run["id"])["detail"]
    ended = world.run(run["id"])["steps"][-2]
    assert (ended["name"], ended["outcome"]) == ("implement", "lacks")
    assert "used more memory than its sandbox may (6Gi)" in ended["detail"]
    world.fake.finish(ROOM)
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "implement"
    told = json.dumps(world.job())
    assert "Run one heavy command at a time" in told and "go on from there" in told
    # 26 December: falcone #2332's reader was ended three times with this said, each time
    # by one test runner that took the processors of the whole machine for its own.
    assert "--maxWorkers=1" in told and "--test-concurrency=1" in told
    with world.sessions.begin() as session:
        project = session.query(ProjectRecord).filter_by(name="falcone-workflow").one()
        assert not project.sandbox_additions
    # A second time the run fails, and says what it was.
    _out_of_memory(world)
    await world.launcher.tick()
    await world.launcher.tick()
    failed = world.run(run["id"])
    assert failed["state"] == "failed"
    assert "used more memory than its sandbox may (6Gi)" in failed["detail"]
    assert "one heavy command at a time had been added" in failed["detail"]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_step_of_fixed_commands_ended_for_its_memory_is_not_taken_again(
    world: Any,  # noqa: F811
) -> None:
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.launcher.tick()
    world.fake.finish(_prepared())
    await world.launcher.tick()
    await world.launcher.tick()
    assert _pod(world) == "install"
    _out_of_memory(world)
    await world.launcher.tick()
    await world.launcher.tick()
    failed = world.run(run["id"])
    assert failed["state"] == "failed"
    assert "used more memory than its sandbox may" in failed["detail"]
    await world.github.aclose()
