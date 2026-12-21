"""From the merge to staging without a hand: where the project says how a merge reaches
its staging, the platform starts the workflow that builds what was merged and follows it,
writes the version that was built to the file that deploys staging, and asks Argo CD to
synchronize where it may. Where the project says nothing, it only waits, as before."""

# Fixtures of other test modules are named as parameters.
# ruff: noqa: F811

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from engineering_control.dashboard.project_records import ProjectInvalid
from engineering_control.dashboard.staging import Staging
from engineering_control.dashboard.without_asking import WithoutAsking
from engineering_control.engine.tasks import Checks, Deployed
from engineering_control.github_app import GitHubAppError
from tests.test_deployed import (
    AFTER,
    BEFORE,
    MERGED,
    PROJECT,
    _bug_flow,
    _merged,
    _staged,
)
from tests.test_sandbox_delivery import REPOSITORY, world  # noqa: F401 - a fixture

WORKFLOW = "release-images.yml"
CHARTS = "gntik-ai/shop-charts"
FILE = "charts/shop/values/staging.yaml"
VALUES = (
    "api:\n  image:\n    tag: sha-eabbbb0\nworker:\n  image:\n    tag: sha-eabbbb0\n"
    "postgres:\n  image:\n    tag: 16.14-alpine\n"
)
WHERE = f"{FILE} of {CHARTS}"
RUN_URL = f"https://github.com/{REPOSITORY}/actions/runs/900"


@pytest.fixture(autouse=True)
def _ask_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub and Argo CD are asked at every pass, and no build is remembered."""
    monkeypatch.setattr(Checks, "POLL_SECONDS", 0)
    monkeypatch.setattr(Checks, "APPEAR_SECONDS", 0)
    monkeypatch.setattr(Deployed, "POLL_SECONDS", 0)
    monkeypatch.setattr(Deployed, "RERUN_SECONDS", 0)
    Deployed.ASKED.clear()


def _built(
    status: str = "in_progress",
    conclusion: str | None = None,
    *,
    sha: str = MERGED,
    number: int = 900,
    ago: float = 0,
) -> dict[str, Any]:
    """A run of the workflow as GitHub lists it."""
    return {
        "id": number,
        "head_sha": sha,
        "status": status,
        "conclusion": conclusion,
        "event": "workflow_dispatch",
        "created_at": datetime.fromtimestamp(time.time() - ago, UTC).isoformat(),
        "html_url": f"https://github.com/{REPOSITORY}/actions/runs/{number}",
    }


async def _releasing(world: Any, *, writer: str = "platform", syncs: bool = True) -> Any:
    """The project has a staging, and says how a merge reaches it."""
    fake = await _staged(world, syncs=syncs)
    world.staging.set_release(
        PROJECT,
        workflow=WORKFLOW,
        writer=writer,
        repository=CHARTS,
        branch="main",
        file=FILE,
    )
    hub = world.hub
    hub.after_merge = MERGED
    hub.files[f"{CHARTS}:{FILE}"] = VALUES
    # What staging runs comes before the merge on main.
    hub.holding.add(MERGED)
    return fake


def _deployment(world: Any, run: dict[str, Any]) -> dict[str, Any]:
    kept: dict[str, Any] = world.run(run["id"])["data"]["deployment"]
    return kept


# --- what the project says ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_project_says_how_a_merge_reaches_its_staging(world: Any) -> None:
    await _staged(world)
    staging: Staging = world.staging
    assert staging.environment(PROJECT)["release"] is None
    assert staging.shown(PROJECT)["environment"]["release"] is None
    shown = staging.set_release(
        PROJECT,
        workflow=f" {WORKFLOW} ",
        inputs={"push": "true"},
        writer="platform",
        repository=CHARTS,
        branch="main",
        file=f"/{FILE}",
        minutes=90,
    )["environment"]["release"]
    assert shown["changed_at"] and {k: v for k, v in shown.items() if k != "changed_at"} == {
        "workflow": WORKFLOW,
        "inputs": {"push": "true"},
        "writer": "platform",
        "repository": CHARTS,
        "branch": "main",
        "file": FILE,
        "form": "same",
        "minutes": 90,
    }
    assert staging.environment(PROJECT)["release"]["file"] == FILE
    # Something else writes the version: where the platform would is not kept.
    other = staging.set_release(PROJECT, workflow=WORKFLOW, repository=CHARTS, file=FILE)
    assert other["environment"]["release"]["writer"] == "other"
    assert other["environment"]["release"]["repository"] == ""
    assert other["environment"]["release"]["minutes"] == 120
    for wrong, said in (
        ({"workflow": "../release.yml"}, "named by its file"),
        ({"workflow": "release"}, "named by its file"),
        ({"workflow": WORKFLOW, "inputs": {"a b": "1"}}, "at most 10 inputs"),
        ({"workflow": WORKFLOW, "inputs": {"tag": "x" * 201}}, "at most 10 inputs"),
        ({"workflow": WORKFLOW, "writer": "nobody"}, "by the platform or by something else"),
        ({"workflow": WORKFLOW, "writer": "platform", "repository": "charts"}, "owner/name"),
        (
            {"workflow": WORKFLOW, "writer": "platform", "repository": CHARTS, "branch": ""},
            "Name the branch",
        ),
        (
            {
                "workflow": WORKFLOW,
                "writer": "platform",
                "repository": CHARTS,
                "branch": "main",
                "file": "charts/../../secrets.yaml",
            },
            "by its path",
        ),
        (
            {
                "workflow": WORKFLOW,
                "writer": "platform",
                "repository": CHARTS,
                "branch": "main",
                "file": FILE,
                "form": "v",
            },
            "names the commit",
        ),
        ({"workflow": WORKFLOW, "minutes": 5}, "10 to 240 minutes"),
        ({"workflow": WORKFLOW, "minutes": 600}, "10 to 240 minutes"),
    ):
        with pytest.raises(ProjectInvalid, match=said):
            staging.set_release(PROJECT, **wrong)  # type: ignore[arg-type]
    assert staging.environment(PROJECT)["release"]["writer"] == "other", "nothing was kept"
    # An empty workflow takes it away: the platform only waits, as before.
    assert staging.set_release(PROJECT, workflow="")["environment"]["release"] is None
    assert staging.environment(PROJECT) == {
        "application": "shop-staging",
        "syncs": False,
        "release": None,
    }


def test_the_console_sets_how_a_merge_reaches_staging_with_the_password(tmp_path: Path) -> None:
    from tests.test_dashboard_web import PASSWORD as ADMIN
    from tests.test_staging import P, connect, post, ready, shown

    client, _repo, fake = ready(tmp_path)
    try:
        assert connect(client).status_code == 200
        assert post(client, P, "staging", application="shop-staging").status_code == 200
        said = {
            "workflow": WORKFLOW,
            "inputs": {"push": "true"},
            "writer": "platform",
            "repository": CHARTS,
            "branch": "main",
            "file": FILE,
            "minutes": 90,
        }
        # It lets the platform write to a repository: not without the password.
        assert post(client, P, "staging/release", **said).status_code == 422
        wrong = post(client, P, "staging/release", **said, current_password=ADMIN[::-1])
        assert wrong.status_code == 403
        assert shown(client)["environment"]["release"] is None
        kept = post(client, P, "staging/release", **said, current_password=ADMIN)
        assert kept.status_code == 200, kept.text
        assert kept.json()["environment"]["release"]["file"] == FILE
        assert shown(client)["environment"]["release"]["inputs"] == {"push": "true"}
        refused = post(
            client, P, "staging/release", **{**said, "file": "../x"}, current_password=ADMIN
        )
        assert refused.status_code in (400, 409, 422), refused.text
        gone = post(client, P, "staging/release", workflow="", current_password=ADMIN)
        assert gone.status_code == 200 and gone.json()["environment"]["release"] is None
        # Saying it starts nothing and writes nothing.
        assert not [call for call in fake.calls if call.endswith("/sync")]
    finally:
        client.close()


# --- GitHub ---------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_github_starts_a_workflow_lists_its_runs_and_takes_a_version_in_a_file(
    world: Any,
) -> None:
    hub, github = world.hub, world.github
    await github.start_workflow(REPOSITORY, WORKFLOW, ref="main", inputs={"push": True})
    assert hub.dispatched == [{"workflow": WORKFLOW, "ref": "main", "inputs": {"push": "True"}}]
    assert hub.tokens[-1]["permissions"] == {"actions": "write"}
    assert hub.tokens[-1]["repositories"] == [REPOSITORY.split("/")[1]]
    for workflow, ref in (("../x.yml", "main"), ("release", "main"), (WORKFLOW, "-bad")):
        with pytest.raises(GitHubAppError, match="not a workflow on a branch"):
            await github.start_workflow(REPOSITORY, workflow, ref=ref)
    # GitHub's own words say why it does not start: an input it requires, say.
    hub.dispatch_refused = (422, "Required input 'tag' not provided")
    with pytest.raises(GitHubAppError) as refused:
        await github.start_workflow(REPOSITORY, WORKFLOW, ref="main")
    assert str(refused.value) == "GitHub answered 422: Required input 'tag' not provided"

    # Its runs, newest first; what is no run of a commit is left out.
    hub.workflow_runs = [
        _built("completed", "success", sha="b" * 40, number=7, ago=600),
        _built(number=9),
        {"id": 8, "head_sha": "short", "status": "queued"},
    ]
    runs = await github.workflow_runs(REPOSITORY, WORKFLOW)
    assert [(run.id, run.status, run.conclusion) for run in runs] == [
        (9, "in_progress", None),
        (7, "completed", "success"),
    ]
    assert hub.tokens[-1]["permissions"] == {"actions": "read"}
    assert (await github.workflow_run(REPOSITORY, 7)).head_sha == "b" * 40
    with pytest.raises(GitHubAppError, match="no workflow run 5"):
        await github.workflow_run(REPOSITORY, 5)

    # One file of another repository: every place that names the old version, one commit.
    key = f"{CHARTS}:{FILE}"
    hub.files[key] = VALUES
    made = await github.replace_in_file(
        CHARTS, branch="main", path=FILE, old=BEFORE, new=AFTER, message="build: staging"
    )
    assert made == ("9" * 40, 2)
    assert hub.files[key].count(AFTER) == 2 and BEFORE not in hub.files[key]
    assert "tag: 16.14-alpine" in hub.files[key], "what is not the project's stays"
    assert hub.file_writes == [{"file": key, "message": "build: staging", "branch": "main"}]
    assert hub.tokens[-1] == {
        "repositories": [CHARTS.split("/")[1]],
        "permissions": {"contents": "write"},
    }
    # A file that does not name it is left as it is; one that is not there is said.
    again = await github.replace_in_file(
        CHARTS, branch="main", path=FILE, old=BEFORE, new=AFTER, message="build: staging"
    )
    assert again == (None, 0) and len(hub.file_writes) == 1
    with pytest.raises(GitHubAppError, match="has no file charts/other.yaml on main"):
        await github.replace_in_file(
            CHARTS, branch="main", path="charts/other.yaml", old="a", new="b", message="m"
        )
    for path, old, new in (("../x", "a", "b"), (FILE, "", "b"), (FILE, "a", "a")):
        with pytest.raises(GitHubAppError, match="not a change of a file"):
            await github.replace_in_file(
                CHARTS, branch="main", path=path, old=old, new=new, message="m"
            )
    await github.aclose()


# --- a merge is brought to staging ----------------------------------------------------------


@pytest.mark.asyncio
async def test_a_merge_is_built_its_version_written_and_staging_synchronized(world: Any) -> None:
    fake = await _releasing(world)
    hub = world.hub
    run = await _merged(world, _bug_flow())
    # Merged. What staging would install does not hold it: the build is asked for.
    assert hub.merged and (run["state"], run["outcome"]) == ("running", "deploying")
    assert run["detail"] == (
        "Staging runs shop-staging: sha-eabbbb0 (deployed from a7f1d7b1). The workflow "
        "release-images.yml was started on main at fffffff to build what was merged."
    )
    assert hub.dispatched == [{"workflow": WORKFLOW, "ref": "main", "inputs": {}}]
    assert run["data"]["deployment"]["stands"] == "building"
    assert world.fake.pods == {}, "no sandbox runs while the merge is brought to staging"

    # GitHub does not say which run it started: the workflow's runs are read for it.
    await world.launcher.tick()
    assert world.run(run["id"])["detail"].endswith(
        "The workflow release-images.yml was started on main at fffffff; GitHub has not "
        "listed its run yet."
    )
    hub.workflow_runs = [_built(), _built("completed", "success", sha="b" * 40, number=7, ago=900)]
    await world.launcher.tick()
    building = world.run(run["id"])
    assert building["detail"] == (
        "Staging runs shop-staging: sha-eabbbb0 (deployed from a7f1d7b1). release-images.yml "
        f"is building fffffff, which holds the merge ({RUN_URL})."
    )
    assert building["data"]["deployment"]["build"]["run"] == 900
    assert building["data"]["deployment"]["build"]["not"] == [], "the newest one held it"

    # Built: the version is written to what deploys staging, once, as one commit.
    hub.workflow_runs[0].update(status="completed", conclusion="success")
    await world.launcher.tick()
    written = world.run(run["id"])
    assert written["detail"] == (
        f"fffffff is built. sha-fffffff was written to {WHERE} in 2 places (99999999)."
    )
    assert written["data"]["deployment"]["stands"] == "pinning"
    assert hub.file_writes == [
        {
            "file": f"{CHARTS}:{FILE}",
            "message": f"build: staging runs sha-fffffff ({REPOSITORY}#77)",
            "branch": "main",
        }
    ]
    assert hub.files[f"{CHARTS}:{FILE}"] == VALUES.replace(BEFORE, AFTER)
    # Until Argo CD has read it, nothing is written again.
    await world.launcher.tick()
    assert world.run(run["id"])["detail"] == (
        f"sha-fffffff was written to {WHERE} (99999999); Argo CD has not read it yet."
    )
    assert len(hub.file_writes) == 1 and fake.synced == []

    # Argo CD reads it: the platform asks it to synchronize, as the project lets it.
    fake.would = AFTER
    await world.launcher.tick()
    assert fake.synced == [{"prune": False, "dryRun": False}]
    assert _deployment(world, run)["stands"] == "syncing"
    fake.phase = "Succeeded"
    await world.launcher.tick()
    there = _deployment(world, run)
    assert there["result"] == "deployed" and there["version"] == AFTER
    assert there["build"]["result"] == "built" and there["pinned"]["tag"] == AFTER
    # One build was asked for, one version written, one synchronization.
    assert len(hub.dispatched) == 1 and len(hub.file_writes) == 1 and len(fake.synced) == 1
    # The bug is then checked on staging, as ever.
    await world.launcher.tick()
    labels = world.fake.only_pod()["metadata"]["labels"]
    assert labels["engineering-control/step"] == "recheck"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_one_build_serves_every_run_whose_merge_it_holds(world: Any) -> None:
    await _releasing(world)
    hub, task = world.hub, Deployed()
    release = world.staging.environment(PROJECT)["release"]
    said: list[tuple[str, str]] = []

    def waiting(text: str, stands: str) -> Any:
        said.append((stands, text))
        return stands

    def stopped(outcome: str, text: str) -> Any:
        said.append((outcome, text))
        return outcome

    async def build(kept: dict[str, Any], made: str = MERGED) -> Any:
        return await task._build(
            world.github, kept, release, REPOSITORY, "main", made, "x", waiting, stopped
        )

    hub.base_head = MERGED
    first: dict[str, Any] = {}
    second: dict[str, Any] = {}
    assert await build(first) == "building" and len(hub.dispatched) == 1
    # A second run whose merge is on main as well finds the asking, and does not ask.
    assert await build(second, "e" * 40) == "building" and len(hub.dispatched) == 1
    assert second["asked"] == first["asked"] and second["head"] == MERGED
    # The build is listed: both follow it, each asking whether it holds its merge.
    hub.workflow_runs = [_built()]
    hub.holding.add(MERGED)
    assert await build(first) == "building" and await build(second, "e" * 40) == "building"
    assert first["run"] == second["run"] == 900
    hub.workflow_runs[0].update(status="completed", conclusion="success")
    assert await build(first) is None and await build(second, "e" * 40) is None
    assert first["result"] == second["result"] == "built" and second["commit"] == MERGED
    # A run that merges later finds that build done and not holding its merge: it asks
    # for one of its own, and somebody else's failed build is left to them.
    hub.holding.clear()
    hub.base_head = "c" * 40
    hub.workflow_runs.insert(0, _built("completed", "failure", sha="c" * 40, number=901, ago=5))
    third: dict[str, Any] = {}
    assert await build(third, "c" * 40) == "building"
    assert len(hub.dispatched) == 2 and third["head"] == "c" * 40 and "run" not in third
    assert third["not"] == [MERGED], "what was asked once is not asked at every pass"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_build_that_fails_is_started_again_once_and_then_said(world: Any) -> None:
    await _releasing(world)
    hub = world.hub
    run = await _merged(world, _bug_flow())
    hub.workflow_runs = [_built("completed", "failure")]
    await world.launcher.tick()
    again = world.run(run["id"])
    assert hub.reran == [900] and again["state"] == "running"
    assert again["detail"].endswith(
        "release-images.yml ended as failure on fffffff; its failed jobs were started "
        f"again ({RUN_URL})."
    )
    # Green the second time: it goes on.
    hub.workflow_runs[0].update(status="completed", conclusion="success")
    await world.launcher.tick()
    assert _deployment(world, run)["stands"] == "pinning" and hub.reran == [900]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_build_that_fails_twice_ends_the_run_and_says_where(world: Any) -> None:
    await _releasing(world)
    hub = world.hub
    run = await _merged(world, _bug_flow())
    hub.workflow_runs = [_built("completed", "failure")]
    await world.launcher.tick()
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "not_built")
    assert ended["detail"] == (
        "Pull request #77 is merged into main. It does not run on staging: "
        "release-images.yml ended as failure on fffffff, also after its failed jobs were "
        f"started again ({RUN_URL}). Nothing is rolled back; the bug's issue stands as the "
        "merge left it."
    )
    assert hub.reran == [900] and hub.file_writes == [] and hub.comments == []
    assert ended["data"]["deployment"]["stands"] == "not_built"
    # Taken up again at the deployment, the run reads GitHub afresh and asks anew.
    stands = world.runs.taking_up(UUID(run["id"]))
    assert (stands["can"], stands["at"], stands["at_pull_request"]) == (True, "deployed", True)
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_workflow_that_cannot_be_started_ends_the_run_in_githubs_words(
    world: Any,
) -> None:
    await _releasing(world)
    world.hub.dispatch_refused = (422, "Required input 'tag' not provided")
    run = await _merged(world, _bug_flow())
    assert (run["state"], run["outcome"]) == ("failed", "not_built")
    assert (
        f"The workflow release-images.yml of {REPOSITORY} could not be started on main to "
        "build what was merged: GitHub answered 422: Required input 'tag' not provided."
    ) in run["detail"]
    assert world.hub.merged, "the merge stands"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_build_github_never_lists_is_said_and_one_that_cannot_be_read_is_waited_for(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _releasing(world)
    hub = world.hub
    run = await _merged(world, _bug_flow())
    # The app may not read Actions for a moment: the run waits and says so.
    hub.denied.add("actions:read")
    await world.launcher.tick()
    unread = world.run(run["id"])
    assert unread["state"] == "running" and unread["data"]["deployment"]["stands"] == "unread"
    assert "(release-images.yml) could not be asked about just now" in unread["detail"]
    hub.denied.clear()
    monkeypatch.setattr(Deployed, "APPEAR_SECONDS", 0)
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "not_built")
    assert (
        "The workflow release-images.yml was started on main at fffffff, and 0 minutes "
        "later GitHub shows no run of it."
    ) in ended["detail"]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_where_something_else_writes_the_version_the_platform_waits_for_it(
    world: Any,
) -> None:
    fake = await _releasing(world, writer="other")
    hub = world.hub
    run = await _merged(world, _bug_flow())
    hub.workflow_runs = [_built("completed", "success")]
    await world.launcher.tick()
    waits = world.run(run["id"])
    assert waits["data"]["deployment"]["stands"] == "not_pinned"
    assert waits["detail"] == (
        "fffffff is built and holds the merge. What shop-staging would install "
        "(sha-eabbbb0) does not name it yet: the project says something else than the "
        "platform writes it there."
    )
    assert hub.file_writes == []
    # It is written by whatever writes it: the platform synchronizes, as it may.
    fake.would = AFTER
    await world.launcher.tick()
    assert fake.synced == [{"prune": False, "dryRun": False}]
    fake.phase = "Succeeded"
    await world.launcher.tick()
    assert _deployment(world, run)["result"] == "deployed"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_version_is_written_only_over_an_older_one_that_the_file_names(
    world: Any,
) -> None:
    await _releasing(world)
    hub = world.hub
    key = f"{CHARTS}:{FILE}"
    hub.files[key] = VALUES.replace(BEFORE, "sha-1234567")
    hub.workflow_runs = [_built("completed", "success")]
    run = await _merged(world, _bug_flow())
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "not_pinned"), ended["detail"]
    assert (
        f"fffffff is built and holds the merge. {WHERE} does not name sha-eabbbb0, which "
        "shop-staging would install: nothing was written."
    ) in ended["detail"]
    assert hub.file_writes == [] and hub.dispatched == [], "what is built is not built again"

    # Read on live on 14 December: Rust and Go were asked for before taking it up. The
    # run stands at a task of the platform's own: there is no sandbox to add them to.
    with pytest.raises(ProjectInvalid, match="in no sandbox. Take it up again without"):
        world.runs.take_up(UUID(run["id"]), by="administrator", first={"add": "rust, go"})
    assert world.run(run["id"])["state"] == "failed"

    # What staging would install is not from before what was built: nothing is written.
    hub.files[key] = VALUES
    hub.holding.clear()
    world.runs.take_up(UUID(run["id"]), by="administrator")
    await world.launcher.tick()
    back = world.run(run["id"])
    assert (back["state"], back["outcome"]) == ("failed", "not_pinned"), back["detail"]
    assert (
        "What shop-staging would install (sha-eabbbb0) is not from before fffffff on main. "
        "Nothing is written: staging is not moved back."
    ) in back["detail"]
    assert hub.file_writes == []

    # GitHub does not take the writing: said in its words. Changed meanwhile: read again.
    hub.holding.add(MERGED)
    hub.file_refused = (409, f"{FILE} does not match")
    world.runs.take_up(UUID(run["id"]), by="administrator")
    await world.launcher.tick()
    again = world.run(run["id"])
    assert again["state"] == "running" and again["data"]["deployment"]["stands"] == "pinning"
    assert again["detail"] == (
        f"fffffff is built. {WHERE} changed while sha-fffffff was written to it; it is read again."
    )
    hub.file_refused = (422, "Changes must be made through a pull request")
    await world.launcher.tick()
    refused = world.run(run["id"])
    assert (refused["state"], refused["outcome"]) == ("failed", "not_pinned")
    assert (
        f"sha-fffffff could not be written to {WHERE}: GitHub answered 422: Changes must "
        "be made through a pull request."
    ) in refused["detail"]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_the_version_is_written_in_the_form_the_workflow_tags_its_builds(
    world: Any,
) -> None:
    fake = await _releasing(world)
    # The workflow for staging publishes git-<commit>, and leaves a release's tags alone.
    world.staging.set_release(
        PROJECT,
        workflow="staging-images.yml",
        writer="platform",
        repository=CHARTS,
        branch="main",
        file=FILE,
        form="git-",
    )
    hub = world.hub
    hub.workflow_runs = [_built("completed", "success")]
    run = await _merged(world, _bug_flow())
    assert run["detail"] == (
        f"fffffff is built. git-fffffff was written to {WHERE} in 2 places (99999999)."
    )
    assert hub.files[f"{CHARTS}:{FILE}"] == VALUES.replace(BEFORE, "git-fffffff")
    assert hub.file_writes[0]["message"] == f"build: staging runs git-fffffff ({REPOSITORY}#77)"
    # It is read as naming the commit, as any such tag: synchronized, and it runs there.
    fake.would = "git-fffffff"
    await world.launcher.tick()
    fake.phase = "Succeeded"
    await world.launcher.tick()
    there = _deployment(world, run)
    assert there["result"] == "deployed" and there["version"] == "git-fffffff"
    # The next version stands on that one, in the same form.
    world.staging.set_release(
        PROJECT,
        workflow="staging-images.yml",
        writer="platform",
        repository=CHARTS,
        branch="main",
        file=FILE,
        form="plain",
    )
    assert world.staging.environment(PROJECT)["release"]["form"] == "plain"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_version_something_else_writes_image_by_image_is_brought_to_its_end(
    world: Any,
) -> None:
    """On live Argo CD Image Updater wrote the build's tag for four of Falcone's six
    images and for the other two a little later. The platform read in between, found two
    versions where it writes over one, and ended the run of a merge that was built."""
    fake = await _releasing(world)
    hub = world.hub
    key = f"{CHARTS}:{FILE}"
    # One image is moved already; the other still names the version from before.
    hub.files[key] = VALUES.replace(BEFORE, AFTER, 1)
    fake.would, fake.also = AFTER, BEFORE
    hub.workflow_runs = [_built("completed", "success")]
    run = await _merged(world, _bug_flow())
    moved = world.run(run["id"])
    assert moved["state"] == "running", moved["detail"]
    assert moved["detail"] == (
        f"fffffff is built. sha-fffffff was written to {WHERE} in 1 place (99999999)."
    )
    assert hub.files[key] == VALUES.replace(BEFORE, AFTER)
    assert _deployment(world, run)["pinned"]["over"] == [BEFORE]
    # Argo CD has not read it yet: nothing is written twice.
    await world.launcher.tick()
    assert _deployment(world, run)["stands"] == "pinning" and len(hub.file_writes) == 1
    # Read: what staging would install is the build, and it is synchronized.
    fake.also = AFTER
    await world.launcher.tick()
    assert world.run(run["id"])["data"]["deployment"]["stands"] == "syncing"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_version_the_other_writer_finished_meanwhile_is_waited_for(world: Any) -> None:
    fake = await _releasing(world)
    hub = world.hub
    # The file holds the build's version everywhere; Argo CD still shows the two.
    hub.files[f"{CHARTS}:{FILE}"] = VALUES.replace(BEFORE, AFTER)
    fake.would, fake.also = AFTER, BEFORE
    hub.workflow_runs = [_built("completed", "success")]
    run = await _merged(world, _bug_flow())
    waits = world.run(run["id"])
    assert waits["state"] == "running" and _deployment(world, run)["stands"] == "pinning"
    assert "something else is writing sha-fffffff there; it is read again" in waits["detail"]
    assert hub.file_writes == []
    fake.also = AFTER
    await world.launcher.tick()
    assert world.run(run["id"])["data"]["deployment"]["stands"] == "syncing"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_version_something_else_wrote_whole_before_the_platform_is_waited_for(
    world: Any,
) -> None:
    # Read on live on 21 December: Argo CD Image Updater wrote the build's one version to
    # the file two minutes before the platform came to it, while Argo CD still showed the
    # one before. The run ended "nothing was written" although the file was right.
    fake = await _releasing(world)
    hub = world.hub
    hub.files[f"{CHARTS}:{FILE}"] = VALUES.replace(BEFORE, AFTER)
    fake.would = BEFORE
    hub.workflow_runs = [_built("completed", "success")]
    run = await _merged(world, _bug_flow())
    waits = world.run(run["id"])
    assert waits["state"] == "running" and _deployment(world, run)["stands"] == "pinning"
    assert (
        f"fffffff is built. {WHERE} names {AFTER} already, written there by something "
        f"else; shop-staging would still install {BEFORE}: Argo CD has not read it yet."
    ) in waits["detail"]
    assert hub.file_writes == []
    # Argo CD reads it: staging is synchronized as after any writing.
    fake.would = AFTER
    await world.launcher.tick()
    assert world.run(run["id"])["data"]["deployment"]["stands"] == "syncing"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_version_argo_cd_never_reads_is_said_and_not_written_twice(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _releasing(world)
    hub = world.hub
    hub.workflow_runs = [_built("completed", "success")]
    run = await _merged(world, _bug_flow())
    assert _deployment(world, run)["stands"] == "pinning" and len(hub.file_writes) == 1
    monkeypatch.setattr(Deployed, "PIN_SECONDS", 0)
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "not_pinned")
    assert (
        f"sha-fffffff was written to {WHERE} (99999999), and 0 minutes later shop-staging "
        "would still install sha-eabbbb0: that file is not what names its version."
    ) in ended["detail"]
    assert len(hub.file_writes) == 1
    await world.github.aclose()


def _written_over(hub: Any, *, after: float = 85) -> None:
    """Something else that writes the version put the old one back."""
    key = f"{CHARTS}:{FILE}"
    hub.files[key] = VALUES
    hub.file_changes[key] = {
        "sha": "9bb54de3" + "0" * 32,
        "commit": {
            "author": {
                "name": "argocd-image-updater",
                "date": datetime.fromtimestamp(time.time() + after, UTC).isoformat(),
            },
            "message": "build: automatic update of shop-staging\n\nupdates image shop-api",
        },
    }


def _evened(detail: str) -> str:
    """The text with the time between the two writes as the test set it: the other writer's
    commit is dated from the clock, and the steps before it take what the machine takes."""
    return re.sub(r"\b(8[5-9]|9\d|1[0-4]\d) seconds later\b", "85 seconds later", detail)


REPLACED = (
    f"sha-fffffff was written to {WHERE} (99999999), and argocd-image-updater replaced it "
    "85 seconds later with sha-eabbbb0 (9bb54de3). Two things write that version, and the "
    "next synchronization takes staging back. Let the other one accept the versions "
    "release-images.yml publishes, or let only one of them write."
)


@pytest.mark.asyncio
async def test_a_version_something_else_writes_over_ends_the_run_and_says_who(world: Any) -> None:
    fake = await _releasing(world)
    hub = world.hub
    hub.workflow_runs = [_built("completed", "success")]
    run = await _merged(world, _bug_flow())
    assert _deployment(world, run)["stands"] == "pinning" and len(hub.file_writes) == 1
    # While the file still names what was written, the platform waits for Argo CD.
    await world.launcher.tick()
    assert world.run(run["id"])["detail"].endswith("Argo CD has not read it yet.")
    # Before Argo CD was asked, the other writer put the old version back.
    _written_over(hub)
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "not_pinned")
    assert _evened(ended["detail"]) == (
        f"Pull request #77 is merged into main. It does not run on staging: {REPLACED} "
        "Nothing is rolled back; the bug's issue stands as the merge left it."
    )
    # Nothing was written again, and Argo CD was not asked.
    assert len(hub.file_writes) == 1 and fake.synced == []
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_version_written_over_after_it_was_synchronized_is_said_too(world: Any) -> None:
    fake = await _releasing(world)
    hub = world.hub
    hub.workflow_runs = [_built("completed", "success")]
    run = await _merged(world, _bug_flow())
    fake.would = AFTER
    await world.launcher.tick()
    assert fake.synced == [{"prune": False, "dryRun": False}] and fake.runs == AFTER
    # Staging runs the merge; Argo CD has not finished, and says what it waits for.
    fake.said = "waiting for completion of hook ExternalSecret/token and 1 more hooks"
    await world.launcher.tick()
    waiting = world.run(run["id"])
    assert (waiting["state"], _deployment(world, run)["stands"]) == ("running", "syncing")
    assert waiting["detail"] == (
        "shop-staging runs sha-fffffff, which holds the merge, and Argo CD has not finished "
        "synchronizing it: waiting for completion of hook ExternalSecret/token and 1 more hooks."
    )
    # The other writer put the old version back: what runs will not stay.
    _written_over(hub)
    fake.would, fake.sync = BEFORE, "OutOfSync"
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "not_pinned")
    assert _evened(ended["detail"]) == (
        "Pull request #77 is merged into main. shop-staging runs sha-fffffff, which holds "
        f"it, and it will not stay there: {REPLACED} Nothing is rolled back; the bug's issue "
        "stands as the merge left it."
    )
    assert len(hub.file_writes) == 1 and len(fake.synced) == 1
    await world.github.aclose()


@pytest.mark.asyncio
async def test_what_runs_the_merge_unnamed_where_staging_deploys_from_is_written_there(
    world: Any,
) -> None:
    fake = await _releasing(world)
    hub = world.hub
    hub.workflow_runs = [_built("completed", "success")]
    # Staging runs the merge already, and what deploys it names the version from before:
    # so a run stands that is taken up after another writer put the old version back.
    fake.runs, fake.sync = AFTER, "OutOfSync"
    run = await _merged(world, _bug_flow())
    written = world.run(run["id"])
    assert (written["state"], _deployment(world, run)["stands"]) == ("running", "pinning")
    assert written["detail"] == (
        f"fffffff is built. sha-fffffff was written to {WHERE} in 2 places (99999999)."
    )
    # The build that made it was found among the workflow's runs: none was asked for.
    assert hub.dispatched == [] and len(hub.file_writes) == 1
    assert hub.files[f"{CHARTS}:{FILE}"] == VALUES.replace(BEFORE, AFTER)
    # Argo CD reads it: what runs is what it would install, and nothing is left to do.
    fake.would, fake.sync = AFTER, "Synced"
    await world.launcher.tick()
    there = _deployment(world, run)
    assert there["result"] == "deployed" and there["version"] == AFTER
    assert fake.synced == [] and len(hub.file_writes) == 1
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_merge_that_did_not_reach_staging_is_taken_up_where_the_project_releases(
    world: Any,
) -> None:
    fake = await _staged(world)
    hub = world.hub
    hub.after_merge = MERGED
    run = await _merged(world, _bug_flow())
    run_id = UUID(run["id"])
    kept = _deployment(world, run)
    world.runs.merge_data(run_id, {"deployment": {**kept, "since": time.time() - 3660}})
    await world.launcher.tick()
    assert world.run(run["id"])["outcome"] == "not_deployed"
    WithoutAsking(world.sessions).save(
        PROJECT, publish_unasked=False, merge_unasked=None, follow_unasked=True
    )

    async def looked() -> dict[str, Any]:
        world.launcher._left_looked = float("-inf")
        await world.launcher.tick()
        found: dict[str, Any] = world.run(run["id"])
        return found

    # The project does not say how a merge reaches its staging: taken up, the run would
    # only wait again. It stands as it ended, and nobody is asked.
    [left] = world.runs.left_behind()
    assert (left["merged"], left["releases"]) == (True, False)
    stands = await looked()
    assert stands["state"] == "failed" and "left" not in stands["data"]
    assert [entry["kind"] for entry in world.runs.inbox()] == []

    # It says so now: the run is taken up at the deployment, and the merge is built.
    world.staging.set_release(
        PROJECT, workflow=WORKFLOW, writer="platform", repository=CHARTS, branch="main", file=FILE
    )
    hub.files[f"{CHARTS}:{FILE}"] = VALUES
    hub.holding.add(MERGED)
    assert world.runs.left_behind()[0]["releases"] is True
    taken = await looked()
    assert (taken["state"], taken["data"]["at"]) == ("running", "deployed")
    assert taken["data"]["left"]["said"] == (
        "Taken up by the platform, because pull request #77 is merged, and the run did not "
        "see it on staging."
    )
    assert taken["detail"].endswith(
        "The workflow release-images.yml was started on main at fffffff to build what was merged."
    )
    assert len(hub.dispatched) == 1 and fake.synced == []
    await world.github.aclose()


@pytest.mark.asyncio
async def test_the_whole_is_given_the_time_the_project_says(world: Any) -> None:
    await _releasing(world, writer="other")
    world.staging.set_release(PROJECT, workflow=WORKFLOW, minutes=30)
    run = await _merged(world, _bug_flow())
    world.hub.workflow_runs = [_built()]
    kept = _deployment(world, run)
    world.runs.merge_data(UUID(run["id"]), {"deployment": {**kept, "since": time.time() - 1860}})
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "not_deployed")
    assert "After 30 minutes it does not run on staging:" in ended["detail"]
    assert "release-images.yml is building fffffff" in ended["detail"]
    await world.github.aclose()
