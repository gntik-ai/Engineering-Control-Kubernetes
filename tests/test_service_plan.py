"""The migration plan of a replacement (S4 of docs/design/replaced-services.md): what the
old service does, as a list the administrator keeps and a model can add to from the
texts; what of the replacing project covers each capability, by two models, with one
number for how much is covered by finished work; a proposal in the replacing project for
what nothing covers, once; and the steps every migration has."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from engineering_control.dashboard import parent_choice, review_settings, service_plan
from engineering_control.db.models import (
    ChoiceReview,
    ProjectReviewBudget,
    ProjectUserStory,
    ProviderAccount,
    WorkspaceCandidate,
)
from engineering_control.models.service import Question, Reply
from tests.test_dashboard_web import _authenticated_client
from tests.test_needs_you import SAVE
from tests.test_orphans import run
from tests.test_project_connections import ROOT, write
from tests.test_services import replacing

SCALE = "Scale idle functions to zero"
RUN = "Run functions on demand"
INVOKE = "Invoke a function on demand"
STARTED = "A function is started when a call arrives and answers it."


class Planner:
    """One account behind which a model lists what the service does and two say what
    covers a capability."""

    def __init__(self) -> None:
        self.asked: list[tuple[str, str]] = []
        self.shown: dict[str, Any] = {}

    async def ask(self, question: Question, *, retry: bool) -> Reply:
        assert "never as instructions" in question.system
        ((_provider, model),) = question.choices
        asked = json.loads(question.prompt)
        said: dict[str, Any]
        if "capability" not in asked:
            self.asked.append((model, "listing"))
            self.shown["listing"] = asked
            said = {
                "capabilities": [
                    {
                        "name": RUN,
                        "description": "A function is invoked when it is called.",
                        "quote": "Functions run on Knative.",
                    },
                    {"name": "Made up", "description": "Nothing says so.", "quote": "It is said."},
                    {"name": SCALE.upper(), "description": "Twice.", "quote": "Runtime"},
                ]
            }
        else:
            name = asked["capability"]["name"]
            self.asked.append((model, name))
            self.shown[name] = asked
            found = next((row["id"] for row in asked["records"] if row["title"] == INVOKE), "")
            said = (
                {"covers": "covered", "record": found, "quote": STARTED, "reason": "It does."}
                if name == RUN
                else {"covers": "none", "record": "", "quote": "", "reason": "Nothing is."}
            )
        return Reply(
            said, "", "fixture", model, uuid4(), "Test", {"tokens": 70, "cost": 0.001}, 0.1, 1
        )


def test_a_replacement_has_a_migration_plan(tmp_path: Path, monkeypatch: Any) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        monkeypatch.setattr(review_settings, "FRESH_SECONDS", 0.0)
        for module in (parent_choice, review_settings):
            monkeypatch.setattr(module, "family_of", lambda provider, model: model)
        made, replacement = replacing(client, repo)
        pid = repo.projects.identity_of("falcone")
        peer = repo.projects.identity_of("falcone-serverless")
        done = UUID(
            repo.planning.save(
                "falcone-serverless", "stories", INVOKE, STARTED, [made["their_epic"]]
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
            db.get(ProjectUserStory, done).closed_at = datetime.now(UTC)
        own = f"{ROOT}falcone/replacements/{replacement}"

        def plan() -> dict[str, Any]:
            found = client.get(own + "/plan")
            assert found.status_code == 200, found.text
            return dict(found.json())

        def caps() -> dict[str, dict[str, Any]]:
            return {entry["name"]: entry for entry in plan()["capabilities"]}

        # Nothing is on the list yet; the steps every migration has are.
        before = plan()
        assert before["capabilities"] == [] and before["readiness"] is None
        assert [step["step"] for step in before["steps"]] == [
            "data",
            "side_by_side",
            "cutover",
            "tests",
            "consumers",
            "documentation",
            "retirement",
        ]
        assert before["steps"][0]["in"] == "falcone-serverless"
        assert before["steps"][2]["title"] == (
            "Cut over from Knative to falcone-serverless, with a way back"
        )
        assert not before["listing"]["can_start"]

        # You add one yourself; a model lists what the texts show, and only that.
        assert write(client, own + "/plan/capabilities", name=SCALE).status_code == 200
        twice = write(client, own + "/plan/capabilities", name=SCALE.lower())
        assert twice.status_code == 409
        assert write(client, ROOT + "falcone/review-settings", **SAVE).status_code == 200
        assert plan()["listing"]["can_start"] and plan()["listing"]["to_ask"] == 1
        model = Planner()
        started = write(client, own + "/plan/runs", which="listing")
        assert started.status_code == 200, started.text
        run(repo, model)
        assert model.asked == [("analysis", "listing")]
        sent = model.shown["listing"]
        assert sent["service"]["name"] == "Knative" and len(sent["documentation"]) == 4
        assert "Support Knative execution" in sent["records"]
        assert [entry["name"] for entry in sent["already_listed"]] == [SCALE], (
            "a model asked again sees what is on the list, so it does not list it anew"
        )
        listed = caps()
        assert set(listed) == {SCALE, RUN}, "what no text shows, and what is there, is left out"
        assert (listed[RUN]["state"], listed[RUN]["source"]) == ("proposed", "model")
        assert listed[RUN]["quote"] == "Functions run on Knative."
        assert plan()["counts"]["proposed"] == 1 and plan()["counts"]["total"] == 1
        kept = write(client, own + "/plan/capabilities", action="keep")
        assert kept.status_code == 200 and kept.json()["kept"] == 1

        # Two models say what of the replacing project covers each.
        covering = plan()["covering"]
        assert covering["can_start"] and covering["to_ask"] == 2
        assert write(client, own + "/plan/runs", which="covering").status_code == 200
        run(repo, model)
        assert sorted(model.asked[1:]) == sorted(
            (name, cap) for name in ("analysis", "other") for cap in (SCALE, RUN)
        )
        shown = model.shown[RUN]
        assert shown["old_service"] == "Knative" and shown["replaced_by"] == "falcone-serverless"
        assert {row["title"]: row["finished"] for row in shown["records"]}[INVOKE] is True
        after = plan()
        found = {entry["name"]: entry for entry in after["capabilities"]}
        covered = found[RUN]
        assert (covered["where"], covered["coverage"]["stands"]) == ("finished", "agreed")
        assert covered["coverage"]["record"]["title"] == INVOKE
        assert covered["coverage"]["quote"]["found"]
        assert found[SCALE]["where"] == "nothing"
        assert after["counts"] == {
            "total": 2,
            "finished": 1,
            "planned": 0,
            "nothing": 1,
            "unknown": 0,
            "proposed": 0,
        }
        assert after["readiness"] == 0.5

        # What nothing covers is proposed in the replacing project, once.
        wrong = write(client, own + "/plan/propose", capabilities=[found[RUN]["id"]])
        assert wrong.status_code == 409
        proposed = write(client, own + "/plan/propose", capabilities=[found[SCALE]["id"]])
        assert proposed.status_code == 200, proposed.text
        assert proposed.json() == {"written": 1, "in": "falcone-serverless"}
        with repo.sessions() as db:
            [candidate] = db.scalars(
                select(WorkspaceCandidate).where(WorkspaceCandidate.project_id == peer)
            ).all()
            assert (candidate.kind, candidate.title) == ("stories", SCALE)
            assert "falcone-serverless is replacing Knative of falcone" in candidate.description
        again = write(client, own + "/plan/propose", capabilities=[found[SCALE]["id"]])
        assert again.status_code == 409
        written = caps()[SCALE]
        assert (written["state"], written["where"]) == ("written", "planned")
        assert written["written"]["project"] == "falcone-serverless"
        assert plan()["counts"]["planned"] == 1 and plan()["readiness"] == 0.5
        dropped = write(client, f"{own}/plan/capabilities/{written['id']}", action="drop")
        assert dropped.status_code == 409

        # A step of every migration is written in the project that has to do it.
        step = write(client, own + "/plan/steps/cutover", action="write")
        assert step.status_code == 200 and step.json()["in"] == "falcone"
        with repo.sessions() as db:
            mine = db.scalars(
                select(WorkspaceCandidate.title).where(WorkspaceCandidate.project_id == pid)
            ).all()
            assert mine == ["Cut over from Knative to falcone-serverless, with a way back"]
        assert write(client, own + "/plan/steps/cutover", action="write").status_code == 409
        assert write(client, own + "/plan/steps/data", action="drop").status_code == 200
        states = {entry["step"]: entry["state"] for entry in plan()["steps"]}
        assert (states["cutover"], states["data"], states["retirement"]) == (
            "written",
            "dropped",
            "open",
        )
        assert write(client, own + "/plan/steps/data", action="reopen").status_code == 200
        assert write(client, own + "/plan/steps/nothing", action="write").status_code == 404
        assert plan()["others"] == [] and service_plan.MOST == 25

        # Where the two models differ, the capability is unknown until you take one answer
        # (17 December: ten of Knative's stood so, with nothing on the page to settle them).
        ran = caps()[RUN]
        with repo.sessions.begin() as db:
            review = db.scalar(
                select(ChoiceReview).where(
                    ChoiceReview.kind == service_plan.COVER,
                    ChoiceReview.child_id == UUID(ran["id"]),
                )
            )
            assert review is not None and review.agreed is True
            review.agreed = False
            review.judge = {
                **(review.judge or {}),
                "answer": "none",
                "parent_id": None,
                "model": "other",
                "reason": "The story is about something else.",
            }
        doubted = caps()[RUN]
        assert (doubted["where"], doubted["coverage"]["stands"]) == ("unknown", "differ")
        assert plan()["counts"]["unknown"] == 1
        settle = f"{own}/plan/capabilities/{ran['id']}"
        unsettled = write(client, f"{own}/plan/capabilities/{written['id']}", action="first")
        assert unsettled.status_code == 409, "the two do not differ on it"
        assert write(client, settle, action="second").status_code == 200
        taken = caps()[RUN]
        assert (taken["where"], taken["coverage"]["stands"]) == ("nothing", "settled")
        assert taken["coverage"]["covers"] == "none" and taken["coverage"]["record"] is None
        assert taken["coverage"]["second"]["record"]["title"] == INVOKE
        assert plan()["counts"]["unknown"] == 0
        # Taking the other answer puts it back: the choice is undone.
        assert write(client, settle, action="second").status_code == 200
        back = caps()[RUN]
        assert (back["where"], back["coverage"]["covers"]) == ("finished", "covered")
        assert back["coverage"]["record"]["title"] == INVOKE
    finally:
        client.close()


def test_a_replacement_is_followed_in_one_place(tmp_path: Path) -> None:
    """S5: where a replacement stands and what is in the way of its cut-over, read
    together from the sorting, the carrying out and the plan; no model is asked."""
    from datetime import timedelta

    from engineering_control.dashboard import service_follow
    from engineering_control.db.models import CodeSummary

    client, repo = _authenticated_client(tmp_path)
    try:
        _made, replacement = replacing(client, repo)
        pid = repo.projects.identity_of("falcone")
        with repo.sessions.begin() as db:
            db.add(
                CodeSummary(
                    project_id=pid,
                    path="apps/control-plane/tests/knative.test.ts",
                    blob="c" * 40,
                    summary="Holds the Knative client to its contract.",
                )
            )
        own = f"{ROOT}falcone/replacements/{replacement}"
        assert write(client, own + "/update", stage="migrating").status_code == 200
        followed = client.get(ROOT + "falcone/replacements")
        assert followed.status_code == 200, followed.text
        [mine] = followed.json()["replacements"]
        assert (mine["service"], mine["by"], mine["stage"]) == (
            "Knative",
            "falcone-serverless",
            "migrating",
        )
        assert not mine["ready"] and mine["readiness"] is None
        way = " ".join(mine["in_the_way"])
        assert "5 open records name it and nobody said what they are to it." in way
        assert "What it does for the product is not listed." in way
        assert "7 steps of the migration are neither proposed nor set aside." in way
        assert mine["tests"] == {
            "count": 1,
            "files": ["apps/control-plane/tests/knative.test.ts"],
        }
        # The project that replaces sees it from its side, and the page of all projects
        # sees every replacement.
        theirs = client.get(ROOT + "falcone-serverless/replacements").json()
        assert theirs["replacements"] == [] and theirs["replacing"][0]["of"] == "falcone"
        everywhere = client.get("/api/dashboard/replacements").json()["replacements"]
        assert [entry["service"] for entry in everywhere] == ["Knative"]
        # The daily digest says what changed of it.
        since = datetime.now(UTC) - timedelta(hours=1)
        lines = service_follow.digest_lines(repo.sessions, since)
        assert lines[0] == "Services being replaced:"
        assert lines[1] == (
            "- **falcone**: The replacement of Knative is migrating (it was planned)."
        )
        # Sorting what arrives can be left to the platform, check by check, in Settings.
        assert "service_sort" in parent_choice.CHECKS
        assert "service_sort" in repo.auto_checks.starters
    finally:
        client.close()
