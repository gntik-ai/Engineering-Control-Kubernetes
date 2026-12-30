"""Changing a flow while it runs: who may change what, and the console."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import httpx
import pytest

from engineering_control.dashboard.without_asking import WithoutAsking
from engineering_control.engine.records import FlowRecords
from tests.test_operations import site  # noqa: F401 - ``site`` is a fixture
from tests.test_supervisor import world  # noqa: F401 - the fixture ``site`` rests on

WHY = "The suite was green on this commit an hour ago."


# --- who may what -----------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_supervisor_changes_a_run_within_what_its_flow_gives(site: Any) -> None:  # noqa: F811
    run = site.runs.start_item(site.item_id, toolchain={})
    run_id = UUID(run["id"])
    turn, token = await site.running_turn("How is the run going?")

    def ask(change: str, **arguments: Any) -> tuple[str, bool]:
        return site.call(
            turn, token, "amend_run", run=run["id"], change=change, reason=WHY, **arguments
        )

    # An instruction and fewer minutes hold at once.
    said, error = ask("instruction", step="repair", instruction="Change the failing check only.")
    assert not error and said.startswith("Done: Change the run"), said
    said, error = ask("minutes", step="implement", minutes=20)
    assert not error and "its minutes (20) changed" in said
    assert [row["by"] for row in site.runs.amendments(run_id)["made"]] == ["supervisor"] * 2
    # More than the flow gives, and which steps the run takes, are the administrator's.
    said, error = ask("rounds", rounds=5)
    assert "Not done" in said and "More rounds than the run's flow gives it." in said
    said, error = ask("skip", step="tests")
    assert "Not done" in said and "Which steps a run takes is yours to say." in said
    assert len(site.runs.amendments(run_id)["made"]) == 2
    # Rounds beyond the ceiling are no change it has at all.
    said, error = ask("grant", more=1)
    assert error and len(site.runs.amendments(run_id)["made"]) == 2
    # Unless the project lets it.
    WithoutAsking(site.sessions).save(
        run["project"], publish_unasked=False, merge_unasked=False, amend_unasked=True
    )
    said, error = ask("skip", step="tests")
    assert not error and "tests is passed." in said
    # What breaks a rule of every flow is refused before anyone is asked, the rule named.
    said, error = ask("skip", step="review")
    assert error and "Refused by the rule publish_reviewed" in said
    said, error = ask("minutes", step="implement", minutes=500)
    assert error and "Refused by the rule setting" in said
    said, error = ask("put_before", step="publish", task="check.secrets", called="again")
    assert error and "Refused by the rule platform_last" in said
    passed = site.runs.amendments(run_id)["made"][-1]
    said, error = site.call(
        turn,
        token,
        "take_back_run_amendment",
        run=run["id"],
        amendment=passed["id"],
        reason="The suite is quick after all.",
    )
    assert not error and site.runs.amendments(run_id)["made"][-1]["taken_back_at"] is not None
    # The record the supervisor reads says what was changed.
    record = site.operations.following.record(run_id)
    assert [row["text"] for row in record["amendments"]] == [
        "repair: its instruction changed.",
        "implement: its minutes (20) changed.",
    ]


@pytest.mark.asyncio
async def test_the_answer_says_whether_the_project_keeps_what_a_run_is_given(site: Any) -> None:  # noqa: F811
    run = site.runs.start_item(site.item_id, toolchain={})
    turn, token = await site.running_turn("Give the run a browser.")

    def put(called: str, before: str, **settings: Any) -> tuple[str, bool]:
        return site.call(
            turn,
            token,
            "amend_run",
            run=run["id"],
            change="put_before",
            step=before,
            task="workspace.provide",
            called=called,
            settings=settings,
            reason="Its browser tests need Chromium.",
        )

    # Kept for the project: the keep is made when the step has added it, and the answer
    # says so. Before, it named the addition alone and the supervisor could not tell.
    said, error = put("provide-chromium", "implement", add="playwright-chromium", keep=True)
    assert not error and "the project keeps it for its next runs" in said, said
    said, error = put("provide-once", "tests", add="playwright-chromium")
    assert not error and "For this run only" in said, said


# --- the console ----------------------------------------------------------------------------


def test_the_console_changes_a_run_and_offers_the_change_to_its_flow(site: Any) -> None:  # noqa: F811
    from fastapi.testclient import TestClient

    from engineering_control.config import Settings
    from engineering_control.dashboard.app import create_app
    from engineering_control.dashboard.repository import DashboardRepository

    run = site.runs.start_item(site.item_id, toolchain={})
    password = "correct horse battery staple"  # noqa: S105 - deterministic test fixture
    repository = DashboardRepository(str(site.sessions.kw["bind"].url))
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
    with client:
        token = client.get("/login/challenge").json()["csrf_token"]
        client.post("/login", data={"csrf_token": token, "password": password})

        def post(path: str, **fields: Any) -> httpx.Response:
            csrf = client.get("/api/dashboard/session").json()["csrf_token"]
            return client.post(f"/api/dashboard{path}", json={"csrf_token": csrf, **fields})

        path = f"/runs/{run['id']}/amendments"
        shown = client.get(f"/api/dashboard/runs/{run['id']}").json()["followed"]
        assert shown["made"] == [] and shown["rounds_allowed"] == 3
        assert {task["id"] for task in shown["tasks"]} >= {"implement", "review", "publish"}
        assert post(path, kind="skip", step="tests", why="no").status_code == 422
        refused = post(path, kind="skip", step="scan", why=WHY)
        assert refused.status_code == 422
        assert "Refused by the rule publish_scanned" in json.dumps(refused.json())
        made = post(path, kind="set", step="implement", value={"minutes": 25}, why=WHY)
        assert made.status_code == 201 and made.json()["by"] == "administrator"
        rounds = post(path, kind="rounds", value={"rounds": 2}, why=WHY)
        assert rounds.status_code == 201
        shown = client.get(f"/api/dashboard/runs/{run['id']}").json()["followed"]
        assert [row["text"] for row in shown["made"]] == [
            "implement: its minutes (25) changed.",
            "The run has 2 rounds.",
        ]
        assert shown["rounds_allowed"] == 2 and shown["rounds"]["used"] == 1
        drawn = client.get(f"/api/dashboard/runs/{run['id']}/flow").json()["document"]
        assert next(t for t in drawn["tasks"] if t["id"] == "implement")["with"]["minutes"] == 25

        # Offered to the flow: its draft with the change, to be tried and published as any.
        offered = post(f"{path}/{made.json()['id']}/to-flow")
        assert offered.status_code == 200, offered.text
        flows = FlowRecords(site.sessions)
        draft = flows.document("deliver-issue", offered.json()["version"])
        assert draft.node("implement").params["minutes"] == 25
        assert flows.version_in_force("deliver-issue") != offered.json()["version"]

        # Rounds beyond the ceiling are granted here, and only to a run that has them all.
        early = post(path, kind="grant", value={"more": 1}, why=WHY)
        assert early.status_code == 422 and "raise its rounds first" in json.dumps(early.json())

        taken = post(f"{path}/{rounds.json()['id']}/take-back")
        assert taken.status_code == 200 and taken.json()["taken_back_at"] is not None
        assert (
            client.get(f"/api/dashboard/runs/{run['id']}").json()["followed"]["rounds_allowed"] == 3
        )

        # The project's switch for which steps a run takes is the administrator's, and off.
        project = run["project"]
        asked = client.get(f"/api/dashboard/projects/{project}/without-asking").json()
        assert asked["amend_unasked"] is False
        saved = post(
            f"/projects/{project}/without-asking",
            current_password=password,
            publish_unasked=False,
            merge_unasked=False,
            amend_unasked=True,
        )
        assert saved.status_code == 200 and saved.json()["amend_unasked"] is True
