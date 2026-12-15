"""The supervisor carries a replacement of a service (Q25): what waits of it gives a turn,
and its tools do what the replacement's page does, up to the stage frozen. The cut-over
and the retirement stay the administrator's."""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from engineering_control.dashboard.project_records import ProjectConflict
from engineering_control.db.models import (
    BacklogItem,
    ProjectRecord,
    SupervisorAction,
    WorkspaceAction,
)
from engineering_control.supervisor import standing
from engineering_control.supervisor.migrations import Migrations
from tests.test_bug_section import GitHub
from tests.test_dashboard_web import _authenticated_client
from tests.test_project_connections import ROOT, write
from tests.test_services import replacing


def test_the_supervisor_carries_a_replacement_up_to_the_cut_over(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        made, replacement = replacing(client, repo)
        key = UUID(replacement)
        own = f"{ROOT}falcone/replacements/{replacement}"
        for kind, record, word in (("issues", "named", "old"), ("epics", "epic", "old")):
            sent = write(client, own + "/marks", kind=kind, record=str(made[record]), mark=word)
            assert sent.status_code == 200, sent.text
        github = GitHub()
        with repo.sessions() as db:
            for name in ("named",):
                item = db.get(BacklogItem, made[name])
                github.issues[item.issue_number] = {
                    "number": item.issue_number,
                    "title": item.title,
                    "body": item.description or "",
                    "state": "open",
                    "labels": [],
                }
        migrations = Migrations(repo.sessions)
        toolbox = repo.toolbox
        sure = {"project": "falcone", "replacement": replacement, "confidence": "high"}

        # What the page shows is what the supervisor reads, with the tool for each.
        read = migrations.read("falcone")
        (entry,) = read["replacements"]
        assert entry["service"] == "Knative" and entry["stage"] == "planned"
        assert entry["by"] == "falcone-serverless"
        whole = migrations.read("falcone", key)
        assert whole["statement"]["stage"] == "planned" and "plan" in whole

        # A planned replacement closes nothing yet.
        with pytest.raises(ProjectConflict):
            toolbox._intent(
                "carry_out_replacement", {**sure, "kind": "close", "digest": "x", "reason": "r"}
            )

        # Moving it to migrating holds at once where the project lets the supervisor work;
        # the cut-over is the administrator's, whatever the project says.
        moving = toolbox._intent(
            "plan_replacement", {**sure, "action": "stage", "stage": "migrating", "reason": "r"}
        )
        assert moving.confirm is None
        toolbox._perform(
            "plan_replacement", {**sure, "action": "stage", "stage": "migrating", "reason": "r"}
        )
        assert migrations.stage_of("falcone", key) == "migrating"
        over = toolbox._intent(
            "plan_replacement", {**sure, "action": "stage", "stage": "cut_over", "reason": "r"}
        )
        assert over.confirm is not None and "administrator" in over.confirm and not over.lifts

        # The batch to close is read with its digest; another digest is refused.
        shown = migrations.lines("falcone", key, "close")
        assert [line["title"] for line in shown["lines"]][0] == "Upgrade Knative to 1.18"
        with pytest.raises(ProjectConflict, match="changed since it was read"):
            toolbox._intent(
                "carry_out_replacement",
                {**sure, "kind": "close", "digest": "other", "reason": "r"},
            )
        asked = {
            **sure,
            "kind": "close",
            "digest": shown["digest"],
            "skip": [str(made["epic"])],
            "reason": "Work on Knative.",
        }
        intent = toolbox._intent("carry_out_replacement", asked)
        assert intent.lifts and "1 line(s)" in intent.summary
        assert toolbox._perform("carry_out_replacement", asked) == {"state": "asked"}

        # The console's worker carries it out, as the page's approval does.
        with repo.sessions.begin() as db:
            db.add(
                SupervisorAction(
                    tool="carry_out_replacement",
                    kind="operate",
                    arguments=asked,
                    outcome="applied",
                    result={"state": "asked"},
                )
            )
        assert asyncio.run(migrations.carry_asked(cast(Any, github))) == 1
        with repo.sessions() as db:
            assert db.get(BacklogItem, made["named"]).state == "done"
            actions = db.query(WorkspaceAction).filter_by(local_id=made["named"]).all()
            assert [a.state_reason for a in actions] == ["not_planned"]
            done = db.query(SupervisorAction).filter_by(tool="carry_out_replacement").one()
            assert done.result["state"] == "carried"
        assert asyncio.run(migrations.carry_asked(cast(Any, github))) == 0

        # What still waits of it gives the supervisor a turn in the project.
        with repo.sessions() as db:
            project = db.query(ProjectRecord).filter_by(name="falcone").one()
            found = standing.survey(db, project)
        (entry,) = found["replacements"]
        assert entry["stage"] == "migrating"
        # The Epic left out has open work under it, which nobody placed yet: the line
        # names it, the supervisor reads it as it reads an Issue and says what it is.
        assert entry["waits"] == [
            "carrying: 1 line(s) to label (carry_out_replacement labels)",
            "carrying: 4 open record(s) under a line to close have no place "
            "(get_item, then place_replacement_record mark)",
            "plan: 7 step(s) of every migration undecided "
            "(plan_replacement write_step or drop_step)",
        ]
        (held,) = [
            line for line in migrations.lines("falcone", key, "close")["lines"] if line["blocked"]
        ]
        assert len(held["under"]) == 4
        (story,) = [entry for entry in held["under"] if entry["kind"] == "stories"]
        record = asyncio.run(toolbox._read("get_item", {"item": story["id"]}))
        assert (record["kind"], record["title"], record["state"]) == (
            "stories",
            story["title"],
            "open",
        )
        assert record["project"] == "falcone" and record["epics"]
        for under in held["under"]:
            placing = {
                **sure,
                "choice": "mark",
                "record": under["id"],
                "kind": under["kind"],
                "place": "keep",
                "reason": "Needed until Knative is retired.",
            }
            assert toolbox._intent("place_replacement_record", placing).lifts
            toolbox._perform("place_replacement_record", placing)
        with repo.sessions() as db:
            project = db.query(ProjectRecord).filter_by(name="falcone").one()
            found = standing.survey(db, project)
        (entry,) = found["replacements"]
        assert not any("under a line" in wait for wait in entry["waits"])
        # Said to be work on Knative, what held the Epic closes with it, though some of
        # it does not name Knative at all.
        for under in held["under"]:
            toolbox._perform(
                "place_replacement_record",
                {**sure, "choice": "mark", "record": under["id"], "kind": under["kind"]}
                | {"place": "old", "reason": "Work on Knative."},
            )
        closing = migrations.lines("falcone", key, "close")["lines"]
        (epic,) = [line for line in closing if line["id"] == str(made["epic"])]
        assert epic["blocked"] is None and epic["under"] == []
        assert {entry["id"] for entry in held["under"]} <= {line["id"] for line in closing}
        reasons = standing.calls_for(found, datetime.now(UTC))
        assert "1 replacement(s) of its services have work that waits" in reasons
        marked = standing.signature(found)
        assert marked != standing.signature({**found, "replacements": []})
        assert '"replacements"' in standing.INSTRUCTIONS
        assert "cut-over and the retirement" in standing.INSTRUCTIONS
    finally:
        client.close()
