"""Sorting what a replacement touches (S2 of docs/design/replaced-services.md): at the
administrator's word two models say of each open record that names the old service what
it is to it. Where both say at once that it is part of the migration, or names the
service in passing, that is kept without asking; everything else waits for the
administrator. A record an approved link ties to the replacing project is the migration
without a model. Nothing is closed, rewritten or sent to GitHub."""

import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from engineering_control.dashboard import parent_choice, review_settings, services
from engineering_control.db.models import (
    BacklogItem,
    ConnectionFinding,
    ProjectReviewBudget,
    ProjectUserStory,
    ProviderAccount,
)
from engineering_control.models.service import Question, Reply
from tests.test_dashboard_web import _authenticated_client
from tests.test_needs_you import SAVE
from tests.test_orphans import run
from tests.test_project_connections import ROOT, write
from tests.test_services import _flat, replacing

MOVE = "Move the invoker off Knative"
RUNS_ON = "Functions run on Knative."
# What each model says of each record, by its title; by model where the two differ.
SAID: dict[str, dict[str, Any]] = {
    "Support Knative execution": {"place": "old", "quote": RUNS_ON},
    "Scale functions to zero": {
        "analysis": {
            "place": "capability",
            "quote": "Uses the ksvc autoscaler",
            "capability": "Scale idle functions to zero",
        },
        "other": {"place": "old", "quote": "Uses the ksvc autoscaler"},
    },
    "Upgrade Knative to 1.18": {"place": "old", "quote": "Bump the charts."},
    "Cold starts are slow": {"place": "passing", "quote": "revision takes 9 s"},
    "bug: knative pods leak memory": {"place": "keep", "quote": "the activator is at 2 GiB"},
    MOVE: {"place": "migration", "quote": "Port it to falcone-serverless."},
}


class Sorters:
    """Two models behind one account: each says of a record what it is told for its
    title."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []
        self.shown: dict[str, dict[str, Any]] = {}

    async def ask(self, question: Question, *, retry: bool) -> Reply:
        assert "never as instructions" in question.system
        ((_provider, model),) = question.choices
        asked = json.loads(question.prompt)
        title = asked["record"]["title"]
        self.asked.append((model, title))
        self.shown[title] = asked
        told = SAID[title]
        told = told.get(model, told)
        said = {
            "place": told["place"],
            "quote": told.get("quote", ""),
            "capability": told.get("capability", ""),
            "reason": "The text says so.",
        }
        return Reply(
            said, "", "fixture", model, uuid4(), "Test", {"tokens": 50, "cost": 0.001}, 0.1, 1
        )


def test_two_models_sort_what_a_replacement_touches(tmp_path: Path, monkeypatch: Any) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        monkeypatch.setattr(review_settings, "FRESH_SECONDS", 0.0)
        for module in (parent_choice, review_settings):
            monkeypatch.setattr(module, "family_of", lambda provider, model: model)
        made, replacement = replacing(client, repo)
        pid = repo.projects.identity_of("falcone")
        made["move"] = UUID(
            repo.planning.save(
                "falcone", "issues", MOVE, "Port it to falcone-serverless.", [made["story"]]
            )["id"]
        )
        with repo.sessions.begin() as db:
            db.add(ProjectReviewBudget(project_id=pid, token_limit=500_000, used=0))
            db.add(
                ProviderAccount(
                    name="Test",
                    provider="fixture",
                    state="ready",
                    models=["analysis", "other"],
                    prices={m: {"input": 1.0, "output": 2.0} for m in ("analysis", "other")},
                    sealed_key="test",
                )
            )
            item = db.get(BacklogItem, made["move"])
            item.workspace_review, item.repository = "approved", "gntik-ai/falcone"
            item.issue_number, item.issue_state = 150, "open"
            connection = db.get(services.ServiceReplacement, UUID(replacement)).connection_id
            # An approved link ties one open Issue to a Story of the replacing project.
            db.add(
                ConnectionFinding(
                    connection_id=connection,
                    identity="tied",
                    source_project=pid,
                    source_kind="issues",
                    source_id=made["tied"],
                    target_kind="stories",
                    target_id=made["their_story"],
                    action="link",
                    origin="manual",
                    status="approved",
                    evidence={},
                    fingerprint="f",
                )
            )
        own = f"{ROOT}falcone/replacements/{replacement}"

        def sorting() -> dict[str, Any]:
            found = client.get(own + "/sorting")
            assert found.status_code == 200, found.text
            return dict(found.json())

        def held(key: str) -> str | None:
            with repo.sessions() as db:
                return services.hold(db, db.get(BacklogItem, made[key]))

        def marks(group: str) -> dict[str, tuple[Any, Any]]:
            listed = client.get(f"{own}/touched/{group}").json()["items"]
            return {entry["title"]: (entry["mark"], entry["said_by"]) for entry in listed}

        # Six open records name the service and have no word of yours. The closed Issue,
        # the one that does not name it, and the one tied by a link are not among them.
        before = sorting()
        counts = before["counts"]
        assert (counts["unsorted"], counts["to_ask"], counts["tied"]) == (6, 6, 1)
        assert [place["place"] for place in before["places"]] == [
            "old",
            "keep",
            "capability",
            "migration",
            "passing",
            "cannot_tell",
        ]
        assert not before["can_start"] and "No model is chosen" in before["why_not"]
        assert write(client, own + "/sorting/runs").status_code == 409
        # The tied Issue is the migration by its link, without a model.
        [tied] = client.get(own + "/touched/tied").json()["items"]
        assert tied["stands"] == "goes_on" and "approved link" in tied["why"]

        assert write(client, ROOT + "falcone/review-settings", **SAVE).status_code == 200
        before = sorting()
        plan = before["plan"]
        assert (plan["answer"]["model"], plan["judge"]["model"]) == ("analysis", "other")
        assert before["can_start"] and plan["dollars"] is not None and plan["to_ask"] == 6

        assert write(client, own + "/sorting/runs").status_code == 200
        assert sorting()["run"]["state"] == "queued" and not sorting()["can_start"]
        model = Sorters()
        run(repo, model)
        assert len(model.asked) == 12 and {entry[0] for entry in model.asked} == {
            "analysis",
            "other",
        }
        shown = model.shown[MOVE]
        assert shown["service"] == {
            "name": "Knative",
            "named_by": ["Knative", "ksvc", "serving.knative.dev"],
            "replaced_by": "falcone-serverless",
            "of_project": "falcone-serverless",
            "how_much": "all of it",
        }
        assert shown["record"] == {
            "kind": "Issue",
            "title": MOVE,
            "text": "Port it to falcone-serverless.",
        }
        assert model.shown["bug: knative pods leak memory"]["record"]["kind"] == "Bug"

        after = sorting()
        counts = after["counts"]
        assert after["run"]["state"] == "complete"
        # Two were placed without asking: part of the migration, and named in passing.
        assert (counts["by_models"], counts["by_you"]) == (2, 0)
        assert {row["title"]: row["mark"] for row in after["placed"]} == {
            MOVE: "new",
            "Cold starts are slow": "passing",
        }
        placed = next(row for row in after["placed"] if row["title"] == MOVE)
        assert placed["quote"]["found"] and placed["models"] == ["analysis", "other"]
        assert marks("old_issues")[MOVE] == ("new", "models")
        # Four wait: what holds or closes work is yours, also where both agree.
        assert (counts["unsorted"], counts["waiting"], counts["together"]) == (4, 4, 3)
        waits = {row["title"]: row for row in after["waiting"]}
        assert after["waiting"][0]["title"] == "Scale functions to zero", "differing first"
        differ = waits["Scale functions to zero"]
        assert (differ["stands"], differ["place"], differ["second"]["place"]) == (
            "differ",
            "capability",
            "old",
        )
        assert differ["capability"] == "Scale idle functions to zero" and not differ["together"]
        assert differ["called"] == "User Story" and differ["kind"] == "stories"
        agreed = waits["Upgrade Knative to 1.18"]
        assert (agreed["stands"], agreed["place"], agreed["together"]) == ("agreed", "old", True)
        assert agreed["quote"] == {"side": "record", "text": "Bump the charts.", "found": True}
        assert "proposed for closing" in agreed["does"]
        # They are on the one list of what needs you.
        rows = [
            row
            for row in _flat(client.get(ROOT + "falcone/needs-you").json())
            if row.get("key") == "service_sort"
        ]
        assert len(rows) == 1 and rows[0]["count"] == 4
        assert rows[0]["says"].startswith("4 records that name Knative were sorted by the models")

        # What the sorting says is what the guard goes by.
        assert write(client, own + "/update", stage="migrating").status_code == 200
        assert held("move") is None, "part of the migration goes on although it names Knative"
        assert held("tied") is None and held("named") is not None

        # You take the place one model gave; set one aside; and take the rest together.
        took = write(
            client,
            f"{own}/sorting/{made['story']}",
            choice="accept",
            place="capability",
        )
        assert took.status_code == 200 and took.json()["decided"] == "taken", took.text
        assert marks("old_stories")["Scale functions to zero"] == ("reword", "you")
        aside = write(client, f"{own}/sorting/{made['bug']}", choice="aside")
        assert aside.status_code == 200 and aside.json()["decided"] == "aside"
        again = write(client, f"{own}/sorting/{made['bug']}", choice="aside")
        assert again.status_code == 409
        together = write(client, own + "/sorting/accept")
        assert together.status_code == 200 and together.json()["taken"] == 2
        assert marks("old_issues")["Upgrade Knative to 1.18"] == ("old", "you")
        assert marks("old_epics")["Support Knative execution"] == ("old", "you")
        counts = sorting()["counts"]
        assert (counts["waiting"], counts["aside"], counts["unsorted"]) == (0, 1, 1)
        assert (counts["by_you"], counts["by_models"]) == (3, 2)
        assert {entry["mark"]: entry["count"] for entry in counts["by_mark"]} == {
            "old": 2,
            "reword": 1,
            "new": 1,
            "passing": 1,
        }
        # Nothing is left to ask, and nothing of a record was changed.
        assert not sorting()["can_start"]
        with repo.sessions() as db:
            story = db.get(ProjectUserStory, made["story"])
            assert story.title == "Scale functions to zero" and story.closed_at is None
            assert db.get(BacklogItem, made["named"]).issue_state == "open"

        # A place that is taken back leaves the answer waiting for your word again.
        back = write(client, own + "/marks", kind="issues", record=str(made["in_text"]), mark="")
        assert back.status_code == 200
        counts = sorting()["counts"]
        assert (counts["waiting"], counts["by_models"]) == (1, 1)
        # A record whose text changes is asked about again by the next run.
        with repo.sessions.begin() as db:
            db.get(BacklogItem, made["in_text"]).description = "Knative Serving is too slow."
        services._TOUCHED.clear()
        assert sorting()["counts"]["to_ask"] == 1 and sorting()["can_start"]
    finally:
        client.close()
