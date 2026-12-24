"""After the merge: the run waits until what it merged runs on the project's staging,
the script that showed the bug there is run against it twice more, and the bug's issue is
told what that showed. Gone: fixed and verified. Still there: the issue is opened again
and the queue is held."""

# Fixtures of other test modules are named as parameters.
# ruff: noqa: F811

from __future__ import annotations

import copy
import json
import time
from typing import Any
from uuid import UUID

import httpx
import pytest

from engineering_control import argo
from engineering_control.dashboard import bug_section
from engineering_control.dashboard.backlog_items import BacklogItems
from engineering_control.dashboard.staging import Staging, StagingUnknown
from engineering_control.db.models import (
    BacklogItem,
    ProjectEnvironment,
    ProjectRecord,
    WorkQueue,
    WorkQueueEntry,
)
from engineering_control.engine import reproduction, validate
from engineering_control.engine.builtin import BUILTIN
from engineering_control.engine.catalogue import TASKS
from engineering_control.engine.document import parse
from engineering_control.engine.records import FlowRecords
from engineering_control.engine.simulate import simulate
from engineering_control.engine.tasks import Checks, Deployed
from engineering_control.github_app import GitHubAppError
from tests.test_sandbox_delivery import (  # noqa: F401 - ``world`` is a fixture
    BUNDLE,
    REPOSITORY,
    _implemented,
    _log,
    _prepared,
    _ran,
    _reviewed,
    _verified,
    world,
)
from tests.test_staging import PASSWORD, SERVER, application

PROJECT = "falcone-workflow"
MERGED = "f" * 40
SCRIPT = "const { launch } = require('sandbox-browser');\n// signs in and reads /session\n"
SHOWN = "BUG SHOWS: signing in with an expired cookie answers 200, not 401"
NOT_SHOWN = "BUG DOES NOT SHOW: an expired cookie answers 401"
BEFORE, AFTER = "sha-eabbbb0", "sha-fffffff"


class Rolling:
    """A made-up Argo CD whose application moves: what runs, what it would install were
    it synchronized, and how it stands. It takes a request to synchronize."""

    def __init__(self) -> None:
        self.owner = REPOSITORY.split("/")[0]
        self.runs = BEFORE
        self.would = BEFORE
        self.also: str | None = None
        self.sync, self.health, self.phase = "Synced", "Healthy", "Succeeded"
        # What Argo CD says of the synchronization it is at.
        self.said = ""
        self.automated = False
        self.parts: list[dict[str, Any]] = []
        self.synced: list[dict[str, Any]] = []
        self.refuses = False
        self.down = False
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(f"{request.method} {path}")
        if path == "/api/v1/session":
            return httpx.Response(200, json={"token": "session-1"})
        if self.down:
            return httpx.Response(503, json={"error": "unavailable"})
        if path == "/api/v1/applications/shop-staging/sync":
            assert request.method == "POST"
            if self.refuses:
                return httpx.Response(403, json={"error": "permission denied"})
            self.synced.append(json.loads(request.content))
            self.runs, self.sync, self.phase = self.would, "Synced", "Running"
            return httpx.Response(200, json={})
        assert request.method == "GET", "apart from a synchronization the platform only reads"
        if path == "/api/v1/applications/shop-staging/manifests":
            made = {
                "kind": "Deployment",
                "spec": {
                    "template": {
                        "spec": {
                            "containers": [
                                {"image": f"ghcr.io/{self.owner}/shop-api:{self.would}"},
                                # A second image of the project's own, where a test says
                                # that it stands at another version for a while.
                                *(
                                    [{"image": f"ghcr.io/{self.owner}/shop-worker:{self.also}"}]
                                    if self.also
                                    else []
                                ),
                                {"image": "docker.io/library/postgres:16.14-alpine"},
                            ]
                        }
                    }
                },
            }
            return httpx.Response(200, json={"manifests": [json.dumps(made)]})
        assert path == "/api/v1/applications/shop-staging"
        found = application(self.owner, self.runs)
        found["spec"]["syncPolicy"] = {"automated": {"enabled": True}} if self.automated else {}
        found["status"]["sync"]["status"] = self.sync
        found["status"]["health"]["status"] = self.health
        found["status"]["operationState"]["phase"] = self.phase
        if self.said:
            found["status"]["operationState"]["message"] = self.said
        found["status"]["resources"] = self.parts
        return httpx.Response(200, json=found)


def _bug_flow() -> dict[str, Any]:
    """Deliver issue with the end of the flows that fix a bug: the deployment, the
    script run again, and the issue told."""
    raw = copy.deepcopy(BUILTIN["deliver-issue"].as_dict())
    tail = {task["id"]: task for task in BUILTIN["fix-bug"].as_dict()["tasks"]}
    tasks = {task["id"]: task for task in raw["tasks"]}
    tasks["deployed"]["next"] = dict(tail["deployed"]["next"])
    raw["tasks"] += [copy.deepcopy(tail["recheck"]), copy.deepcopy(tail["told"])]
    return raw


async def _staged(world: Any, *, syncs: bool = False) -> Rolling:
    """The project has a staging that an application of Argo CD deploys."""
    with world.sessions.begin() as db:
        project = db.query(ProjectRecord).filter_by(name=PROJECT).one()
        project.application_url = "https://shop.example.com/"
        db.add(
            ProjectEnvironment(
                project_id=project.id,
                name="staging",
                application="shop-staging",
                state="never",
                syncs=syncs,
            )
        )
    fake = Rolling()
    argo._SESSIONS.clear()
    staging = Staging(world.sessions, b"k" * 32, transport=httpx.MockTransport(fake))
    await staging.connect(SERVER, "admin", PASSWORD)
    engine = next(flow for flow in world.launcher.flows.values() if hasattr(flow, "services"))
    engine.services.staging = staging
    engine.services.backlog = BacklogItems(world.sessions)
    world.staging = staging
    return fake


async def _merged(world: Any, raw: dict[str, Any] | None = None, **known: Any) -> dict[str, Any]:
    """A run of the flow as far as the merge, which the platform does once all is green."""
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    flows = FlowRecords(world.sessions)
    if raw is not None:
        flows.save_draft("deliver-issue", raw)
        flows.publish("deliver-issue")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    for name, log in (
        ("prepare", _prepared()),
        ("implement", _implemented()),
        ("review", _reviewed()),
        ("verify", _verified()),
        ("bundle", _log([_ran("bundle", "2 files")], artifact=BUNDLE)),
    ):
        await world.step(name, log)
    world.runs.merge_data(
        UUID(run["id"]),
        {
            "application": {"url": "https://shop.example.com/", "hosts": ["shop.example.com"]},
            "reproduction": {"outcome": "shows", "why": SHOWN, "script": SCRIPT},
            **known,
        },
    )
    # GitHub's checks are green as soon as they are asked: the platform merges by itself.
    world.hub.check_runs = [{"name": "build", "status": "completed", "conclusion": "success"}]
    world.runs.decide(UUID(run["id"]), "publish")
    await world.launcher.tick()
    merged: dict[str, Any] = world.run(run["id"])
    return merged


def _again(first: tuple[str, int], second: tuple[str, int]) -> str:
    return _log(
        [
            _ran("place"),
            _ran("again 1", f"signing in\n{first[0]}\n", exit_code=first[1]),
            _ran("again 2", f"signing in\n{second[0]}\n", exit_code=second[1]),
        ]
    )


def _item(world: Any) -> BacklogItem:
    with world.sessions() as db:
        return db.get_one(BacklogItem, world.item_id)


@pytest.fixture(autouse=True)
def _ask_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub and Argo CD are asked at every pass."""
    monkeypatch.setattr(Checks, "POLL_SECONDS", 0)
    monkeypatch.setattr(Checks, "APPEAR_SECONDS", 0)
    monkeypatch.setattr(Deployed, "POLL_SECONDS", 0)


# --- what they are -----------------------------------------------------------------------


def test_three_tasks_follow_the_merge() -> None:
    deployed, recheck, told = (
        TASKS[key] for key in ("deploy.argocd", "staging.recheck", "staging.result")
    )
    # The deployment is followed by the platform itself, and a sandbox may come after it.
    assert (deployed.where, deployed.returns, deployed.outcomes) == (
        "platform",
        True,
        ("deployed", "none"),
    )
    assert deployed.needs == ("merge",) and deployed.produces == ("deployment",)
    assert [(p.name, p.default) for p in deployed.params] == [("minutes", 60)]
    # The script is run again without an agent, against staging.
    assert (recheck.where, recheck.account, recheck.staging) == ("sandbox", False, True)
    assert recheck.outcomes == ("gone", "shows", "unsure", "none")
    assert not (recheck.writes or recheck.publishes or recheck.approval)
    # What is written to the issue leaves the platform: a run of the lab stops before it.
    assert (told.where, told.publishes, told.adds, told.merges) == ("platform", True, False, False)
    assert told.needs == ("deployment", "staging_check")
    for key in ("deliver-issue", "fix-bug", "fix-bug-weighed"):
        flow = BUILTIN[key]
        assert validate.problems(flow) == [], key
        nodes = {node.id: node for node in flow.nodes}
        assert nodes["merge"].next == {"ok": "deployed", "changed": "checks", "conflicts": "behind"}
        if key == "deliver-issue":
            # An enhancement ends at its deployment: nothing is checked on staging yet.
            assert nodes["deployed"].next == {} and "recheck" not in nodes
            continue
        assert nodes["deployed"].next == {"deployed": "recheck"}
        assert nodes["recheck"].next == {"gone": "told", "shows": "told", "unsure": "told"}
        assert nodes["told"].task == "staging.result" and nodes["told"].next == {}
    assert validate.problems(parse(_bug_flow())) == []
    # A deployment cannot be followed where nothing was merged.
    unmerged = _bug_flow()
    tasks = {task["id"]: task for task in unmerged["tasks"]}
    tasks["checks"]["next"]["passed"] = "deployed"
    assert validate.errors(parse(unmerged)), "the deployment needs the merge"


def test_on_paper_the_last_check_ends_the_run_one_of_three_ways() -> None:
    flow, fixed = BUILTIN["fix-bug"], {"fixed": ["passes"]}

    def ends(**told: list[str]) -> tuple[list[str], dict[str, str]]:
        gone = simulate(flow, outcomes={**fixed, **told})
        return [f"{step['task']}:{step['outcome']}" for step in gone["steps"]][-3:], gone["ends"]

    assert ends() == (
        ["deployed:deployed", "recheck:gone", "told:ok"],
        {
            "how": "done",
            "text": "Staging no longer shows the bug: its issue says so and stays closed.",
        },
    )
    path, end = ends(recheck=["shows"])
    assert path[-2:] == ["recheck:shows", "told:ok"] and end["how"] == "failed"
    assert end["text"].startswith("Staging still shows the bug with the fix on it")
    assert ends(recheck=["unsure"])[1]["text"].startswith("Staging did not say whether")
    # A project with no staging ends at the merge, as before there were these tasks.
    path, end = ends(deployed=["none"])
    assert path[-1] == "deployed:none"
    assert end == {
        "how": "done",
        "text": "The pull request is merged. The project names no staging.",
    }


def test_two_runs_of_the_kept_script_say_whether_the_bug_is_gone() -> None:
    def run(line: str, code: int) -> dict[str, Any]:
        return {"stdout": f"signing in\n{line}\n", "exit_code": code}

    shows, clean = run(SHOWN, 3), run(NOT_SHOWN, 0)
    outcome, why, how = reproduction.after([clean, clean])
    assert (outcome, why) == ("gone", NOT_SHOWN)
    assert [entry["ended"] for entry in how] == ["does_not_show", "does_not_show"]
    assert reproduction.after([shows, shows])[:2] == ("shows", SHOWN)
    # Once in two tells nothing of the fix, and neither does a script that broke.
    outcome, why, _how = reproduction.after([shows, clean])
    assert outcome == "unsure" and f"run 1: {SHOWN}" in why and f"run 2: {NOT_SHOWN}" in why
    assert reproduction.after([clean, {"stdout": "TypeError\n", "exit_code": 1}])[0] == "unsure"
    assert reproduction.after([clean])[0] == "unsure"
    assert reproduction.after([])[1].endswith("it was not run.")


def test_what_argo_cd_would_install_is_read_from_its_manifests() -> None:
    manifests = [
        json.dumps(
            {
                "kind": "Deployment",
                "spec": {
                    "template": {
                        "spec": {
                            "initContainers": [
                                {"image": "ghcr.io/Example/shop-migrate:sha-1234567"}
                            ],
                            "containers": [
                                {"image": "ghcr.io/example/shop-api:sha-1234567"},
                                {"image": "docker.io/library/postgres:16"},
                            ],
                        }
                    }
                },
            }
        ),
        "not json",
        {"kind": "CronJob", "spec": {"jobTemplate": {"spec": {"template": {"spec": {
            "containers": [{"image": "ghcr.io/example/shop-api:sha-1234567"}]}}}}}},
    ]  # fmt: skip
    images = argo.images_of(manifests)
    assert images == [
        "docker.io/library/postgres:16",
        "ghcr.io/Example/shop-migrate:sha-1234567",
        "ghcr.io/example/shop-api:sha-1234567",
    ]
    tags = argo.own_tags(images, "example/shop")
    assert tags == ["sha-1234567"] and argo.commit_of(tags) == "1234567"
    # Images of others are not the project's, and two tags name no one commit.
    assert argo.own_tags(images, "other/shop") == []
    assert argo.commit_of(["sha-1234567", "sha-7654321"]) is None
    assert argo.commit_of(["1.4.0"]) is None
    # An image pinned by its digest names no version; a tag beside a digest still does.
    digest = "sha256:" + "9e" * 32
    pinned = [
        *images,
        f"ghcr.io/example/engine@{digest}",
        f"ghcr.io/example/ui:sha-7654321@{digest}",
    ]
    assert argo.own_tags(pinned, "example/shop") == ["sha-1234567", "sha-7654321"]
    # A part that is not healthy is named with what Argo CD says of it.
    found = application("example")
    found["status"]["resources"] = [
        {"kind": "Deployment", "name": "shop-api", "health": {"status": "Healthy"}},
        {
            "kind": "Deployment",
            "name": "shop-console",
            "health": {"status": "Degraded", "message": "Back-off pulling\n image"},
        },
    ]
    found["status"]["operationState"] = {"phase": "Running", "message": "waiting for sync"}
    read = argo.installed(found, "example/shop")
    assert read["unhealthy"] == ["Deployment/shop-console: Back-off pulling image"]
    assert (read["operation"], read["operation_said"]) == ("Running", "waiting for sync")


# --- GitHub ------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_github_says_whether_a_commit_holds_another_and_an_issue_is_told_once(
    world: Any,
) -> None:
    hub, github = world.hub, world.github
    # A tag names the first characters of a commit: the same commit holds itself.
    assert await github.holds(REPOSITORY, MERGED, "fffffff") is True
    assert not [call for call in hub.calls if "/compare/" in call[1]], "nothing was asked"
    assert await github.holds(REPOSITORY, MERGED, "1234567") is False
    hub.holding = {"1234567"}
    assert await github.holds(REPOSITORY, MERGED, "1234567") is True
    assert hub.tokens[-1]["permissions"] == {"contents": "read"}
    with pytest.raises(GitHubAppError):
        await github.holds(REPOSITORY, MERGED, "main")

    marker = "<!-- engineering-control:staging-check:one -->"
    told = await github.tell_issue(REPOSITORY, 11, "Fixed and verified.", marker, state="closed")
    assert told == {"written": True, "before": "open"}
    assert hub.tokens[-1]["permissions"] == {"issues": "write"}
    assert hub.comments == [f"Fixed and verified.\n\n{marker}"]
    assert hub.issue_changes == [{"state": "closed", "state_reason": "completed"}]
    # Said again: nothing is written twice, and a closed issue is not closed again.
    again = await github.tell_issue(REPOSITORY, 11, "Fixed and verified.", marker, state="closed")
    assert again == {"written": False, "before": "closed"}
    assert len(hub.comments) == 1 and len(hub.issue_changes) == 1
    # Still there: said, and the issue is opened again.
    other = "<!-- engineering-control:staging-check:two -->"
    await github.tell_issue(REPOSITORY, 11, "Still shows.", other, state="open")
    assert hub.issue_changes[-1] == {"state": "open", "state_reason": "reopened"}
    # As it is: a comment only.
    await github.tell_issue(REPOSITORY, 11, "A note.", "<!-- three -->")
    assert len(hub.comments) == 3 and len(hub.issue_changes) == 2
    assert len(hub.revoked) == len(hub.tokens), "every token is given back"
    await github.aclose()


# --- a run -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_fix_is_followed_to_staging_checked_there_and_the_bug_is_verified(
    world: Any,
) -> None:
    fake = await _staged(world)
    run = await _merged(world, _bug_flow())
    # Merged; what staging runs is older and nothing newer is built yet.
    assert world.hub.merged and (run["state"], run["outcome"]) == ("running", "deploying")
    assert run["data"]["at"] == "deployed"
    assert run["detail"] == (
        "Staging runs shop-staging: sha-eabbbb0 (deployed from a7f1d7b1). What shop-staging "
        "would install (sha-eabbbb0) does not hold the merge yet: its image is not built, or "
        "its tag is not written to what deploys staging."
    )
    assert run["data"]["deployment"]["stands"] == "not_built"
    assert "GET /api/v1/applications/shop-staging/manifests" in fake.calls
    assert world.fake.pods == {}, "no sandbox runs while the deployment is waited for"

    # The image is built and its tag written; nobody synchronizes, and the platform may not.
    fake.would = AFTER
    await world.launcher.tick()
    waiting = world.run(run["id"])
    assert waiting["data"]["deployment"]["stands"] == "not_synced"
    assert waiting["detail"] == (
        "What shop-staging would install (sha-fffffff) holds the merge, and nothing "
        "synchronizes it: Argo CD does it when it is told, and the project does not let the "
        "platform ask. Synchronize it, or let the platform, on the project's page under "
        "Staging."
    )
    assert fake.synced == []

    # Synchronized by somebody; it comes up.
    fake.runs, fake.health, fake.phase = AFTER, "Progressing", "Running"
    await world.launcher.tick()
    assert world.run(run["id"])["data"]["deployment"]["stands"] == "not_healthy"
    fake.health, fake.phase = "Healthy", "Succeeded"
    await world.launcher.tick()
    there = world.run(run["id"])
    assert there["data"]["deployment"]["result"] == "deployed"
    assert there["data"]["deployment"]["version"] == AFTER
    assert there["data"]["deployment"]["said"] == (
        "shop-staging runs sha-fffffff, which holds pull request #77. It is synchronized and "
        "healthy."
    )
    assert there["data"]["staging"]["commit"] == "fffffff"

    # The script kept from before the fix is run twice more, as it was, without an agent.
    await world.launcher.tick()
    pod = world.fake.only_pod()
    assert pod["metadata"]["labels"]["engineering-control/step"] == "recheck"
    job = world.job()
    assert [command["name"] for command in job["commands"]] == ["place", "again 1", "again 2"]
    place, again = job["commands"][0], job["commands"][1]
    assert place["stdin"] == SCRIPT and reproduction.SCRIPT in place["argv"][-1]
    assert again["argv"] == ["node", reproduction.SCRIPT] and again["allow_failure"]
    assert again["env"]["APPLICATION_URL"] == "https://shop.example.com/"
    assert "agent" not in json.dumps(job) and PASSWORD not in json.dumps(job)
    world.fake.finish(_again((NOT_SHOWN, 0), (NOT_SHOWN, 0)))
    for _ in range(3):
        await world.launcher.tick()

    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("succeeded", "verified")
    assert ended["detail"] == (
        "Fixed and verified: #11 no longer shows on shop-staging (sha-fffffff), which holds "
        "pull request #77. The issue says so and is closed."
    )
    steps = {step["name"]: step for step in ended["steps"]}
    assert (steps["recheck"]["outcome"], steps["recheck"]["detail"]) == (
        "gone",
        f"The bug no longer shows on staging (sha-fffffff). {NOT_SHOWN}",
    )
    assert ended["data"]["staging_check"]["outcome"] == "gone"
    # The issue is told once, by the system, and closed as completed.
    [comment] = world.hub.comments
    assert comment.startswith("Fixed and verified on staging.")
    assert "- Fixed by pull request #77." in comment
    assert "- shop-staging runs `sha-fffffff`, which holds it." in comment
    assert NOT_SHOWN in comment and f"staging-check:{run['id']}" in comment
    assert world.hub.issue_changes == [{"state": "closed", "state_reason": "completed"}]
    # The bug stands as fixed and verified, and says by what.
    item = _item(world)
    assert item.issue_state == "closed" and item.facts["github_state_reason"] == "completed"
    check = item.facts["staging_check"]
    assert (check["outcome"], check["pull"], check["version"]) == ("gone", 77, AFTER)
    assert bug_section.staging_check(item) == "gone"
    assert bug_section.triage_of(item, None) == "verified"
    assert bug_section.STATES["verified"] == "Fixed and verified"
    with world.sessions() as db:
        from engineering_control.db.models import SandboxRun

        fix = bug_section.fix_of(item, db.get_one(SandboxRun, UUID(run["id"])))
    assert fix["says"] == (
        "Fixed by pull request #77 and verified: it no longer shows on staging (sha-fffffff)."
    )
    assert await world.launcher.tick() == 0, "a run that ended is left alone"
    assert len(world.hub.comments) == 1
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_bug_that_still_shows_is_opened_again_and_its_queue_is_held(world: Any) -> None:
    fake = await _staged(world, syncs=True)
    # GitHub closed the issue at the merge, as a pull request that names it does.
    fake.would = "sha-1234567"
    world.hub.holding = {"1234567"}
    run = await _merged(world, _bug_flow())
    # The project lets the platform ask: Argo CD is asked once, for what holds the merge.
    assert fake.synced == [{"prune": False, "dryRun": False}]
    assert run["data"]["deployment"]["stands"] == "syncing"
    assert run["detail"] == (
        "What shop-staging would install (sha-1234567) holds the merge; Argo CD was asked to "
        "synchronize it."
    )
    await world.launcher.tick()
    assert len(fake.synced) == 1, "asked once, not at every pass"
    assert world.run(run["id"])["detail"] == (
        "shop-staging runs sha-1234567, which holds the merge, and Argo CD has not finished "
        "synchronizing it."
    )
    assert world.run(run["id"])["data"]["deployment"]["stands"] == "syncing"
    fake.phase = "Succeeded"
    world.hub.issue_state = "closed"
    with world.sessions.begin() as db:
        item = db.get_one(BacklogItem, world.item_id)
        item.issue_state = "closed"
        queue = WorkQueue(
            project_id=item.project_id, name="Bugs, most severe first", state="running"
        )
        db.add(queue)
        db.flush()
        db.add(
            WorkQueueEntry(
                queue_id=queue.id,
                item_id=item.id,
                position=1,
                state="running",
                run_id=UUID(run["id"]),
            )
        )
        queue_id = queue.id
    await world.launcher.tick()
    await world.launcher.tick()
    assert world.fake.only_pod()["metadata"]["labels"]["engineering-control/step"] == "recheck"
    world.fake.finish(_again((SHOWN, 3), (SHOWN, 3)))
    for _ in range(3):
        await world.launcher.tick()

    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "still_shows")
    assert ended["detail"] == (
        f"#11 still shows on shop-staging (sha-1234567), which holds pull request #77: {SHOWN} "
        "The issue is open again and says so. The queue “Bugs, most severe first” is held. "
        "Nothing was rolled back."
    )
    [comment] = world.hub.comments
    assert comment.startswith("Still shows on staging after the fix.")
    assert "The issue is open again. Nothing was rolled back." in comment and SHOWN in comment
    assert world.hub.issue_changes == [{"state": "open", "state_reason": "reopened"}]
    with world.sessions() as db:
        queue = db.get_one(WorkQueue, queue_id)
        assert queue.state == "paused"
        assert queue.pause_reason == (
            "The fix of #11 was merged and deployed, and the bug still shows on staging "
            "(sha-1234567). Look at its run, then resume the queue."
        )
    # The bug is not fixed: it is in progress again, came back, and says what staging showed.
    item = _item(world)
    assert item.issue_state == "open" and item.state == "proposed"
    assert item.facts["reopened"] == 1 and bug_section.staging_check(item) == "shows"
    assert bug_section.triage_of(item, None) == "in_progress"
    # Nothing is rolled back by the platform: Argo CD was asked for one synchronization.
    assert [call for call in fake.calls if call.startswith("POST")] == [
        "POST /api/v1/session",
        "POST /api/v1/applications/shop-staging/sync",
    ]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_what_the_script_cannot_tell_leaves_the_bug_fixed_and_writes_nothing(
    world: Any,
) -> None:
    fake = await _staged(world)
    fake.runs = fake.would = AFTER
    run = await _merged(world, _bug_flow())
    assert run["data"]["deployment"]["result"] == "deployed"
    await world.launcher.tick()
    world.fake.finish(_again((NOT_SHOWN, 0), (SHOWN, 3)))
    for _ in range(3):
        await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("succeeded", "unconfirmed")
    assert ended["detail"].startswith(
        "Pull request #77 is merged and runs on shop-staging (sha-fffffff). Whether the bug "
        "still shows there could not be told: The script did not say the same thing twice"
    )
    assert ended["detail"].endswith("The bug stays fixed, not verified.")
    assert world.hub.comments == [] and world.hub.issue_changes == []
    item = _item(world)
    assert bug_section.staging_check(item) == "unsure"
    # With its issue closed by the merge it stands as fixed, not as verified.
    item.issue_state, item.facts = "closed", {**item.facts, "github_state_reason": "completed"}
    assert bug_section.triage_of(item, None) == "fixed"
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_bug_no_script_showed_ends_at_its_deployment(world: Any) -> None:
    fake = await _staged(world)
    fake.runs = fake.would = AFTER
    run = await _merged(world, _bug_flow(), reproduction={"outcome": "does_not_show", "script": ""})
    await world.launcher.tick()
    job = world.job()
    assert [command["name"] for command in job["commands"]] == ["nothing"]
    world.fake.finish(_log([_ran("nothing")]))
    for _ in range(3):
        await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("succeeded", "not_checked")
    assert ended["detail"].startswith("No script showed this bug on staging before the fix")
    assert world.hub.comments == [] and bug_section.staging_check(_item(world)) == ""
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_deployment_that_does_not_come_is_said_with_where_it_stands(world: Any) -> None:
    fake = await _staged(world)
    run = await _merged(world, _bug_flow())
    assert run["data"]["deployment"]["stands"] == "not_built"
    # Argo CD cannot be read for a pass: the run waits, and says so.
    fake.down = True
    await world.launcher.tick()
    waiting = world.run(run["id"])
    assert waiting["state"] == "running" and waiting["data"]["deployment"]["stands"] == "unread"
    assert waiting["detail"].startswith("Argo CD could not be read just now:")
    fake.down = False
    # Its time passes with nothing built.
    kept = world.run(run["id"])["data"]["deployment"]
    world.runs.merge_data(UUID(run["id"]), {"deployment": {**kept, "since": time.time() - 61 * 60}})
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "not_deployed")
    assert ended["detail"].startswith(
        "Pull request #77 is merged into main. After 60 minutes it does not run on staging: "
        "Staging runs shop-staging: sha-eabbbb0"
    )
    assert "its image is not built" in ended["detail"]
    assert ended["detail"].endswith(
        "Nothing is rolled back; the bug's issue stands as the merge left it."
    )
    assert ended["data"]["deployment"]["stands"] == "not_built"
    assert world.hub.comments == [] and world.fake.pods == {}
    await world.github.aclose()


@pytest.mark.asyncio
async def test_a_deployment_that_is_not_healthy_is_told_and_not_rolled_back(
    world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = await _staged(world, syncs=True)
    fake.runs = fake.would = AFTER
    fake.health = "Degraded"
    fake.parts = [
        {
            "kind": "Deployment",
            "name": "shop-api",
            "health": {"status": "Degraded", "message": "Back-off restarting failed container"},
        }
    ]
    run = await _merged(world, _bug_flow())
    # A rollout passes through it: it is waited for a while first.
    assert (run["state"], run["data"]["deployment"]["stands"]) == ("running", "not_healthy")
    assert run["detail"] == (
        "shop-staging runs sha-fffffff, which holds the merge, and is not healthy yet: "
        "Deployment/shop-api: Back-off restarting failed container."
    )
    monkeypatch.setattr(Deployed, "DEGRADED_SECONDS", 0)
    await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "unhealthy")
    assert ended["detail"] == (
        "Pull request #77 is merged into main. shop-staging runs sha-fffffff, which holds it, "
        "and is not healthy: Deployment/shop-api: Back-off restarting failed container. "
        "Nothing is rolled back: that is yours."
    )
    assert fake.synced == [], "what already runs is not synchronized again"
    assert world.hub.comments == []
    await world.github.aclose()


@pytest.mark.asyncio
async def test_argo_cd_that_synchronizes_by_itself_is_waited_for_and_one_that_refuses_is_said(
    world: Any,
) -> None:
    fake = await _staged(world, syncs=True)
    fake.would, fake.sync, fake.automated = AFTER, "OutOfSync", True
    run = await _merged(world, _bug_flow())
    assert run["detail"] == (
        "What shop-staging would install (sha-fffffff) holds the merge; Argo CD synchronizes "
        "it by itself."
    )
    assert fake.synced == []
    # Not by itself, and the account may not synchronize: said, and asked again next pass.
    fake.automated, fake.refuses = False, True
    await world.launcher.tick()
    refused = world.run(run["id"])
    assert refused["data"]["deployment"]["stands"] == "not_synced"
    assert refused["detail"].startswith(
        "What shop-staging would install (sha-fffffff) holds the merge, and Argo CD could "
        "not be asked to synchronize it: Argo CD has no application shop-staging that the "
        "account admin can synchronize."
    )
    fake.refuses = False
    await world.launcher.tick()
    assert fake.synced == [{"prune": False, "dryRun": False}]
    await world.github.aclose()


@pytest.mark.asyncio
async def test_what_only_waits_to_be_removed_does_not_keep_a_merge_from_being_deployed(
    world: Any,
) -> None:
    fake = await _staged(world)
    # Staging keeps what what deploys it names no longer: Argo CD says OutOfSync for it.
    kept = {"kind": "ConfigMap", "status": "OutOfSync", "requiresPruning": True}
    changed = {"kind": "Deployment", "name": "shop-api", "status": "OutOfSync"}
    fake.runs = fake.would = AFTER
    fake.sync = "OutOfSync"
    fake.parts = [{**kept, "name": "proof-1"}, {**kept, "name": "proof-2"}, changed]
    run = await _merged(world)
    # A part that differs from what is wanted: it is waited for.
    assert (run["state"], run["data"]["deployment"]["stands"]) == ("running", "not_healthy")
    assert run["detail"].endswith("which holds the merge; it is OutOfSync and Healthy.")
    # Only what waits to be removed is left: the merge is deployed, and it is said.
    fake.parts = [{**kept, "name": "proof-1"}, {**kept, "name": "proof-2"}]
    await world.launcher.tick()
    done = world.run(run["id"])
    assert done["data"]["deployment"]["result"] == "deployed"
    assert done["data"]["deployment"]["said"] == (
        "shop-staging runs sha-fffffff, which holds pull request #77. Everything it installs "
        "is synchronized and healthy; Argo CD says OutOfSync for 2 parts that only wait to be "
        "removed."
    )
    assert fake.synced == [], "nothing is synchronized or removed for it"
    await world.github.aclose()


@pytest.mark.parametrize(
    ("sync", "parts", "expected"),
    [
        ("OutOfSync", [], []),
        ("OutOfSync", [{"status": "OutOfSync"}], []),
        ("OutOfSync", [{"status": "OutOfSync", "requiresPruning": True}], ["Job/a"]),
        # A hook has no status of its own, and a part that is synchronized is no matter.
        (
            "OutOfSync",
            [
                {"status": "OutOfSync", "requiresPruning": True},
                {"requiresPruning": True},
                {"status": "Synced"},
            ],
            ["Job/a"],
        ),
        ("Unknown", [{"status": "OutOfSync", "requiresPruning": True}], []),
        ("Synced", [], []),
    ],
)
def test_what_is_left_over(sync: str, parts: list[dict[str, Any]], expected: list[str]) -> None:
    named = [{"kind": "Job", "name": "a", **part} for part in parts]
    assert argo.left_over({"sync": {"status": sync}, "resources": named}) == expected


@pytest.mark.asyncio
async def test_a_project_with_no_staging_ends_at_the_merge_as_before(world: Any) -> None:
    run = await _merged(world)
    assert (run["state"], run["outcome"]) == ("succeeded", "merged")
    assert run["detail"] == (
        "Pull request #77 is merged into main. The project names no staging, so where it is "
        "deployed is not followed."
    )
    assert "deployment" not in run["data"] and world.fake.pods == {}
    await world.github.aclose()


@pytest.mark.asyncio
async def test_an_enhancement_ends_once_it_runs_on_staging(world: Any) -> None:
    fake = await _staged(world)
    fake.runs = fake.would = AFTER
    run = await _merged(world)
    assert (run["state"], run["outcome"]) == ("succeeded", "deployed")
    assert run["detail"] == (
        "shop-staging runs sha-fffffff, which holds pull request #77. It is synchronized and "
        "healthy."
    )
    assert world.hub.comments == [] and world.fake.pods == {}
    await world.github.aclose()


@pytest.mark.asyncio
async def test_an_issue_that_cannot_be_written_to_waits_for_the_administrator(
    world: Any,
) -> None:
    fake = await _staged(world)
    fake.runs = fake.would = AFTER
    world.hub.comment_refused = (403, "Resource not accessible by integration")
    run = await _merged(world, _bug_flow())
    await world.launcher.tick()
    world.fake.finish(_again((NOT_SHOWN, 0), (NOT_SHOWN, 0)))
    for _ in range(3):
        await world.launcher.tick()
    waiting = world.run(run["id"])
    assert (waiting["state"], waiting["outcome"]) == ("waiting", "issue_untold")
    assert waiting["detail"].startswith(
        f"Staging was asked about the fix of #11 ({NOT_SHOWN}), and that could not be "
        "written to the issue:"
    )
    assert bug_section.staging_check(_item(world)) == "", "nothing is said before it is written"
    # Said again once GitHub takes it: the script is not run again.
    world.hub.comment_refused = None
    world.runs.decide(UUID(run["id"]), "publish")
    for _ in range(2):
        await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("succeeded", "verified")
    assert len(world.hub.comments) == 1 and world.fake.pods == {}
    assert [step["name"] for step in ended["steps"]].count("recheck") == 1
    await world.github.aclose()


@pytest.mark.asyncio
async def test_the_issue_may_be_left_as_it_is(world: Any) -> None:
    fake = await _staged(world)
    fake.runs = fake.would = AFTER
    world.hub.comment_refused = (403, "Resource not accessible by integration")
    run = await _merged(world, _bug_flow())
    await world.launcher.tick()
    world.fake.finish(_again((SHOWN, 3), (SHOWN, 3)))
    for _ in range(3):
        await world.launcher.tick()
    assert world.run(run["id"])["outcome"] == "issue_untold"
    world.runs.decide(UUID(run["id"]), "discard")
    for _ in range(2):
        await world.launcher.tick()
    ended = world.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "still_shows")
    assert ended["detail"].endswith("The issue was not told, as the administrator said.")
    assert world.hub.comments == [] and world.hub.issue_changes == []
    # What staging showed is kept on the bug all the same.
    assert bug_section.staging_check(_item(world)) == "shows"
    await world.github.aclose()


# --- the project's setting ---------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_platform_synchronizes_only_where_the_project_says_it_may(world: Any) -> None:
    fake = await _staged(world)
    staging: Staging = world.staging
    assert staging.environment(PROJECT) == {
        "application": "shop-staging",
        "syncs": False,
        "release": None,
    }
    with pytest.raises(StagingUnknown) as refused:
        await staging.sync(PROJECT)
    assert "does not let the platform" in str(refused.value)
    assert fake.synced == []
    assert staging.allow_sync(PROJECT, True)["environment"]["syncs"] is True
    await staging.sync(PROJECT)
    assert fake.synced == [{"prune": False, "dryRun": False}]
    # What it would install is read beside what runs; reading asks Argo CD to compare first.
    fake.would = AFTER
    read = await staging.read(PROJECT, target=True)
    assert read["target"] == {"tags": [AFTER], "commit": "fffffff"}
    assert "GET /api/v1/applications/shop-staging/manifests" in fake.calls
    staging.allow_sync(PROJECT, False)
    assert staging.environment(PROJECT)["syncs"] is False
