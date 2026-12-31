"""Showing a bug on staging before it is fixed: an agent leaves a script that says by
itself whether the bug shows, the platform runs it twice more without the agent, and
only two runs that say the same thing count. What comes of it is one of three: the bug
shows (and is confirmed by that), it does not, or it cannot be told."""

# Fixtures of other test modules are named as parameters.
# ruff: noqa: F811

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select

from engineering_control import argo
from engineering_control.dashboard import bug_section
from engineering_control.dashboard.staging import Staging
from engineering_control.db.models import (
    BacklogItem,
    BugRecord,
    ProjectEnvironment,
    ProjectRecord,
    SandboxRun,
)
from engineering_control.engine import reproduction, validate
from engineering_control.engine.builtin import BUILTIN
from engineering_control.engine.catalogue import TASKS
from engineering_control.engine.library import traits
from engineering_control.sandbox.egress import granted
from tests.test_fix_bug import (
    FOUND,
    _bench_pod,
    _ran_test,
    _running,
    _sandbox,
    _step_pod,
    _steps,
    _to_bugs,
)
from tests.test_model_edits import stage  # noqa: F401 - a fixture
from tests.test_sandbox_delivery import _implemented, _log, _prepared, _ran, world  # noqa: F401
from tests.test_staging import PASSWORD, SERVER, Argo
from tests.test_workbench import _tool_log

SHOWN = "BUG SHOWS: signing in with an expired cookie answers 200, not 401"
NOT_SHOWN = "BUG DOES NOT SHOW: an expired cookie answers 401"


def _run(line: str, code: int, **more: Any) -> dict[str, Any]:
    return {"stdout": f"signing in as the test user\n{line}\n", "exit_code": code, **more}


def test_only_two_runs_that_say_the_same_count() -> None:
    shows, clean = _run(SHOWN, 3), _run(NOT_SHOWN, 0)
    # Twice with the same line: it shows, whatever the agent believed.
    for said in ("shows", "does_not_show", "cannot_tell"):
        assert reproduction.judged(said, [shows, shows])[:2] == ("shows", SHOWN)
    # Twice, but what was seen differs from run to run: not one thing, so not a reason.
    other = _run("BUG SHOWS: order 8841 answers 500", 3)
    outcome, why, how = reproduction.judged("shows", [shows, other])
    assert outcome == "cannot_tell" and "not with the same line" in why
    assert [run["ended"] for run in how] == ["shows", "shows"]
    # Once in two is not a reproduction.
    outcome, why, _how = reproduction.judged("shows", [shows, clean])
    assert outcome == "cannot_tell" and "did not say the same thing twice" in why
    assert f"run 1: {SHOWN}" in why and f"run 2: {NOT_SHOWN}" in why
    # Twice not shown: it does not show, unless the agent itself could not tell.
    assert reproduction.judged("does_not_show", [clean, clean])[:2] == (
        "does_not_show",
        NOT_SHOWN,
    )
    assert reproduction.judged("shows", [clean, clean])[0] == "does_not_show"
    assert reproduction.judged("cannot_tell", [clean, clean])[0] == "cannot_tell"
    # The line and the code have to agree, and a run has to end.
    assert reproduction.ended(_run(SHOWN, 0))[0] == "unknown"
    assert reproduction.ended(_run(NOT_SHOWN, 3))[0] == "unknown"
    assert reproduction.ended(_run("BUG SHOWS:", 3))[0] == "unknown", "it says what was seen"
    assert reproduction.ended(_run(SHOWN, 3, timed_out=True)) == (
        "unknown",
        "It did not end in time.",
    )
    assert reproduction.ended({"stdout": "", "exit_code": 97})[1] == (
        "No script was left where it was to be."
    )
    crashed = {"stdout": "TypeError: x is undefined\n", "exit_code": 1}
    assert "ended with code 1" in reproduction.ended(crashed)[1]
    # An agent that could not tell and left no script: that is what is said.
    none = {"stdout": "", "exit_code": 97}
    assert reproduction.judged("cannot_tell", [none, none])[:2] == (
        "cannot_tell",
        "The agent could not tell whether the bug shows.",
    )
    assert reproduction.judged("shows", [])[0] == "cannot_tell"


def test_the_task_and_the_flow_say_what_they_are() -> None:
    kind = TASKS["staging.reproduce"]
    assert (kind.where, kind.account, kind.staging) == ("sandbox", True, True)
    assert kind.outcomes == ("shows", "does_not_show", "cannot_tell")
    # It changes nothing and publishes nothing, and it does not keep a flow from starting
    # for a project that has no staging, as a task that needs the application does.
    assert not (kind.writes or kind.publishes or kind.application or kind.approval)
    flow = BUILTIN["fix-bug"]
    assert validate.problems(flow) == []
    assert traits(flow) == {
        "writes": True,
        "produces": False,
        "publishes": True,
        "browses": False,
        "stages": True,
    }
    nodes = {node.id: node for node in flow.nodes}
    assert nodes["tests"].next == {"passed": "installed", "failed": "installed"}
    assert nodes["installed"].next == {"read": "staging", "unknown": "reproduce"}
    # Shown, not shown or not to be told there: a test is written next. Many a bug is in
    # what staging does not show, and the agent has twenty minutes to look, not fifty.
    assert nodes["staging"].next == {
        "shows": "reproduce",
        "does_not_show": "reproduce",
        "cannot_tell": "reproduce",
    }
    assert nodes["staging"].params["minutes"] == 20
    weighed = {node.id: node for node in BUILTIN["fix-bug-weighed"].nodes}
    assert set(weighed["staging"].next.values()) == {"suspects"}
    assert set(weighed["staging"].next) == {"shows", "does_not_show", "cannot_tell"}


async def staged(stage: Any) -> Argo:
    """The project of the run has a staging: an application of Argo CD is named for it,
    its application's address and hosts are said, and a test identity is stored."""
    _to_bugs(stage)
    with stage.sessions.begin() as db:
        item = db.get_one(BacklogItem, stage.item_id)
        item.issue_labels, item.issue_state = ["bug"], "open"
        project = db.get_one(ProjectRecord, item.project_id)
        project.application_url = "https://shop.example.com/"
        project.application_hosts = ["api.shop.example.com"]
        project.application_identity_at = datetime.now(UTC)
        db.add(
            ProjectEnvironment(
                project_id=project.id, name="staging", application="shop-staging", state="never"
            )
        )
        owner = str(project.source_repository).split("/")[0]
    fake = Argo(owner)
    argo._SESSIONS.clear()
    staging = Staging(stage.sessions, b"k" * 32, transport=httpx.MockTransport(fake))
    await staging.connect(SERVER, "admin", PASSWORD)
    engine = next(flow for flow in stage.launcher.flows.values() if hasattr(flow, "services"))
    engine.services.staging = staging
    return fake


async def to_staging(stage: Any, run_id: str) -> dict[str, Any]:
    """As far as the step that looks at staging: the clone, the installation, the tests,
    and what is installed, read without an agent."""
    await stage.step("prepare", _prepared())
    stage.door.answers = [_log([_ran("staging", "")])]
    await stage.launcher.tick()
    pod = _bench_pod(stage, run_id)
    assert pod is not None
    _running(pod)
    for _ in range(3):
        await stage.launcher.tick()
        step = _steps(stage, run_id).get("installed")
        if step is not None and step["state"] == "succeeded":
            break
    assert step is not None
    return step  # type: ignore[no-any-return]


def looked(answer: dict[str, Any], first: tuple[str, int], second: tuple[str, int]) -> str:
    """The log of the step: the agent's answer, then the platform's own two runs."""
    return _log(
        [
            _ran("clear"),
            _ran("agent", '{"type":"turn"}\n'),
            _ran("answer", json.dumps(answer)),
            _ran("restore"),
            _ran("again 1", f"{first[0]}\n", exit_code=first[1]),
            _ran("again 2", f"{second[0]}\n", exit_code=second[1]),
            _ran("script", "const { launch } = require('sandbox-browser');\n"),
        ]
    )


def said(answer: str, **more: Any) -> dict[str, Any]:
    return {
        "answer": answer,
        "summary": "Signed in, let the cookie expire, and called the session again.",
        "observed": "The call is answered 200 with the old session.",
        "tried": ["Sign in as the test user", "Wait for the cookie to expire", "Call /session"],
        "missing": "",
        **more,
    }


def bug_of(stage: Any, run_id: str) -> tuple[dict[str, Any], str, BugRecord | None]:
    with stage.sessions() as db:
        item = db.get_one(BacklogItem, stage.item_id)
        run = db.get_one(SandboxRun, UUID(run_id))
        record = db.scalars(select(BugRecord).where(BugRecord.item_id == item.id)).first()
        fix = bug_section.fix_of(item, run)
        return fix, bug_section.triage_of(item, record, fix), record


@pytest.mark.asyncio
async def test_a_bug_that_shows_on_staging_is_confirmed_and_goes_on_to_its_test(
    stage: Any,
) -> None:
    await staged(stage)
    # A bug nobody gave a severity may start where staging confirms it; elsewhere not.
    with stage.sessions() as db:
        item = db.get_one(BacklogItem, stage.item_id)
        project = db.get_one(ProjectRecord, item.project_id)
        engine = bug_section._engine(db, project)
        idle = bug_section.fix_of(item, None)
        assert engine["confirms"] is True
        assert bug_section.why_no_fix(item, None, idle, engine["confirms"]) is None
        assert "Give the bug a severity first" in str(bug_section.why_no_fix(item, None, idle))
    run = stage.runs.start_item(stage.item_id, toolchain=stage.toolchain)
    # The run is told where staging answers, without anybody asking for a browser.
    assert run["data"]["application"]["url"] == "https://shop.example.com/"
    installed = await to_staging(stage, run["id"])
    assert (installed["outcome"], installed["detail"]) == (
        "read",
        "shop-staging: sha-eabbbb0 (deployed from a7f1d7b1)",
    )
    assert stage.run(run["id"])["data"]["staging"]["commit"] == "eabbbb0"

    job = await _sandbox(
        stage, "staging", looked(said("shows"), (SHOWN, 3), (SHOWN, 3)), _implemented()
    )
    names = [command["name"] for command in job["commands"]]
    assert names[0] == "clear" and names[-4:] == ["restore", "again 1", "again 2", "script"]
    agent = next(command for command in job["commands"] if command["name"] == "agent")
    asked = agent["stdin"]
    assert "Do not fix it" in asked and "Signing in fails with an expired cookie" in asked
    assert "Staging runs version sha-eabbbb0 (commit eabbbb0 of the repository)" in asked
    assert reproduction.SCRIPT in asked and "BUG SHOWS:" in asked and "exit code 3" in asked
    # A failed call kept from before the fix stays failed for ever.
    assert "It judges only what it makes happen itself, in that run." in asked
    assert "/run/application/password" in asked and "api.shop.example.com" in asked
    # The platform's own runs: the same script, the same address, and no agent.
    again = next(command for command in job["commands"] if command["name"] == "again 1")
    assert again["argv"][-1].endswith(f"exec node {reproduction.SCRIPT}")
    assert again["env"]["APPLICATION_URL"] == "https://shop.example.com/"
    assert again["allow_failure"] and again["timeout"] == reproduction.RUN_SECONDS
    assert "the argo password" not in json.dumps(job), "no password of Argo CD in a sandbox"

    shown = _steps(stage, run["id"])["staging"]
    assert (shown["state"], shown["outcome"]) == ("succeeded", "shows")
    assert shown["detail"] == f"The bug shows on staging. {SHOWN}"
    kept = stage.run(run["id"])["data"]["reproduction"]
    assert (kept["outcome"], kept["why"], kept["staging"]) == ("shows", SHOWN, "sha-eabbbb0")
    assert kept["script"].startswith("const { launch }"), "kept for the check after the fix"
    assert [entry["ended"] for entry in kept["runs"]] == ["shows", "shows"]
    # Shown on staging, the bug is confirmed, and it was seen in what is installed.
    fix, stands, record = bug_of(stage, run["id"])
    assert record is not None and record.confirmed_at is not None and record.severity is None
    assert record.seen_in == "shop-staging: sha-eabbbb0 (deployed from a7f1d7b1)"
    assert stands == "in_progress" and fix["staging"]["outcome"] == "shows"
    # The test is written next, as before there was a staging.
    assert _steps(stage, run["id"])["reproduce"]["state"] == "succeeded"
    await stage.http.aclose()
    await stage.github.aclose()


@pytest.mark.asyncio
async def test_the_sandbox_reaches_staging_and_nothing_else_of_the_project(stage: Any) -> None:
    await staged(stage)
    run = stage.runs.start_item(stage.item_id, toolchain=stage.toolchain)
    await to_staging(stage, run["id"])
    await stage.launcher.tick()
    pod = _step_pod(stage, "staging")
    env = {entry["name"]: entry["value"] for entry in pod["spec"]["containers"][0]["env"]}
    key = stage.launcher.grant_key
    for host in ("shop.example.com", "api.shop.example.com"):
        assert granted(key, env["SANDBOX_BROWSER_GRANT"], host), host
    assert not granted(key, env["SANDBOX_BROWSER_GRANT"], "argocd.example.com")
    volume = next(v for v in pod["spec"]["volumes"] if v["name"] == "identity")
    assert volume["secret"]["secretName"].startswith("application-")
    await stage.http.aclose()
    await stage.github.aclose()


@pytest.mark.asyncio
async def test_what_staging_cannot_tell_is_tried_in_a_test_before_it_waits_for_the_reporter(
    stage: Any,
) -> None:
    await staged(stage)
    run = stage.runs.start_item(stage.item_id, toolchain=stage.toolchain)
    await to_staging(stage, run["id"])
    # The agent believes it shows; run again, the script says so once in two.
    answer = said("shows", missing="Which account the cookie belongs to.")
    await _sandbox(stage, "staging", looked(answer, (SHOWN, 3), (NOT_SHOWN, 0)))
    # The run does not end there: a test at the head of the default branch is tried.
    going = stage.run(run["id"])
    assert going["state"] == "running"
    told = _steps(stage, run["id"])["staging"]
    assert told["outcome"] == "cannot_tell" and "did not say the same thing twice" in told["detail"]
    assert going["data"]["reproduction"]["script"] == "", "a script that shows nothing is not kept"
    no_test = {
        "decision": "BLOCKED",
        "summary": "",
        "tests": [],
        "blocked_reason": "The report names no account, so no test can sign in as it.",
    }
    await _sandbox(stage, "reproduce", _implemented("chatgpt", no_test))
    for _ in range(2):
        await stage.launcher.tick()
    ended = stage.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("failed", "blocked")
    assert [step["name"] for step in ended["steps"]][-3:] == ["installed", "staging", "reproduce"]
    fix, stands, record = bug_of(stage, run["id"])
    # Not confirmed, and it says what the report lacks.
    assert record is None or record.confirmed_at is None
    assert stands == "needs_report" and fix["cannot_tell"] and not fix["cannot_reproduce"]
    assert fix["says"].startswith("It could not be told whether the bug shows on staging")
    assert "The report would have to say: Which account the cookie belongs to." in fix["says"]
    await stage.http.aclose()
    await stage.github.aclose()


@pytest.mark.asyncio
async def test_a_bug_that_shows_neither_on_staging_nor_in_a_test_cannot_be_reproduced(
    stage: Any,
) -> None:
    await staged(stage)
    run = stage.runs.start_item(stage.item_id, toolchain=stage.toolchain)
    await to_staging(stage, run["id"])
    await _sandbox(
        stage,
        "staging",
        looked(said("does_not_show"), (NOT_SHOWN, 0), (NOT_SHOWN, 0)),
        _implemented(),
    )
    shown = _steps(stage, run["id"])["staging"]
    assert (shown["outcome"], shown["detail"]) == (
        "does_not_show",
        f"The bug does not show on staging. {NOT_SHOWN}",
    )
    # The head of the default branch is asked next, by the test: it passes there too.
    stage.door.answers = [_tool_log("tests", {**FOUND, "ran": [_ran_test(0)], "passed": True})]
    for _ in range(3):
        await stage.launcher.tick()
    ended = stage.run(run["id"])
    assert (ended["state"], ended["outcome"]) == ("succeeded", "not_reproduced")
    fix, stands, record = bug_of(stage, run["id"])
    assert stands == "cannot_reproduce" and fix["cannot_reproduce"] and not fix["cannot_tell"]
    assert fix["says"] == (
        "Cannot reproduce: the bug does not show on staging (sha-eabbbb0), and no test "
        "could show it at the head of the default branch."
    )
    assert record is None or record.confirmed_at is None
    assert bug_section.STATES["cannot_reproduce"] == "Cannot reproduce"
    await stage.http.aclose()
    await stage.github.aclose()
