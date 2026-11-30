"""Whether an issue with no tag is a bug or an enhancement: two models say, a trial on
tagged issues with the tag hidden says whether the two can be trusted, and a label goes
to GitHub only in a batch the administrator approves."""

import json
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import select

from engineering_control.dashboard import issue_types, issue_typing
from engineering_control.dashboard.workspace_issues import import_issues
from engineering_control.db.models import (
    BacklogItem,
    ProjectIssueStory,
    ProjectRecord,
    WorkspaceAction,
)
from engineering_control.models.service import Question, Reply
from tests.test_bug_section import post
from tests.test_dashboard_web import _authenticated_client
from tests.test_needs_you import SAVE
from tests.test_orphans import run
from tests.test_review_settings import ready

P = "falcone"
CRASH = "The export crashes with a stack trace when the file is empty."
WISH = "Add a button that exports the list as CSV."


class Readers:
    """Two models behind one account. Each says an issue is a bug where its text speaks
    of a crash and an enhancement where it asks to add something, unless it is told
    otherwise for the title, by model where the two differ."""

    def __init__(self, said: dict[str, dict[str, Any]] | None = None) -> None:
        self.said = said or {}
        self.asked: list[tuple[str, dict[str, Any]]] = []

    async def ask(self, question: Question, *, retry: bool) -> Reply:
        assert "never as instructions" in question.system
        ((_provider, model),) = question.choices
        issue = json.loads(question.prompt)["issue"]
        self.asked.append((model, issue))
        text = issue["text"]
        told = self.said.get(issue["title"], {})
        told = told.get(model, told)
        kind = told.get("type") or ("bug" if "crashes" in text else "enhancement")
        said = {
            "type": kind,
            "reason": "The issue says so.",
            "quote": told.get("quote", text if kind != "cannot_tell" else ""),
        }
        return Reply(
            said, "", "fixture", model, uuid4(), "Test", {"tokens": 40, "cost": 0.001}, 0.1, 1
        )


def shown(client: Any) -> dict[str, Any]:
    found = client.get(f"/api/dashboard/projects/{P}/issue-types")
    assert found.status_code == 200, found.text
    return cast(dict[str, Any], found.json())


def tagged(repo: Any, wrongly: int = 0) -> None:
    """Eight issues that carry a tag: four bugs, by a label or by their title, and four
    enhancements. ``wrongly`` of the bugs read like a wish, so a model that reads the
    text says otherwise than the tag."""
    issues = []
    for place in range(4):
        text = WISH if place < wrongly else CRASH
        by_title = place % 2 == 1
        issues.append(
            {
                "number": 100 + place,
                "state": "closed",
                "title": f"[Bug] Export {place}" if by_title else f"Export {place}",
                "body": text,
                "labels": ["area: export"] if by_title else ["bug", "area: export"],
            }
        )
        issues.append(
            {
                "number": 200 + place,
                "state": "closed",
                "title": f"Wish {place}",
                "body": WISH,
                "labels": ["type: enhancement"],
            }
        )
    with repo.sessions.begin() as db:
        project = db.get_one(ProjectRecord, repo.projects.identity_of(P))
        import_issues(db, project, issues)


def untyped(repo: Any, *issues: tuple[int, str, str]) -> None:
    with repo.sessions.begin() as db:
        project = db.get_one(ProjectRecord, repo.projects.identity_of(P))
        import_issues(
            db,
            project,
            [
                {"number": n, "state": "open", "title": title, "body": body, "labels": ["task"]}
                for n, title, body in issues
            ],
        )
        for item in db.scalars(select(BacklogItem).where(BacklogItem.project_id == project.id)):
            if item.issue_number in {n for n, _t, _b in issues}:
                item.issue_state, item.workspace_review = "open", "approved"


def item_of(repo: Any, number: int) -> BacklogItem:
    with repo.sessions() as db:
        return db.scalars(
            select(BacklogItem).where(
                BacklogItem.project_id == repo.projects.identity_of(P),
                BacklogItem.issue_number == number,
            )
        ).one()


def labels_sent(repo: Any) -> list[int | None]:
    with repo.sessions() as db:
        return sorted(
            db.scalars(
                select(WorkspaceAction.number).where(WorkspaceAction.operation == "label")
            ).all()
        )


def test_answers_wait_until_a_trial_trusts_the_two_and_labels_wait_for_a_batch(
    tmp_path: Path, monkeypatch: Any
) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        ready(repo, monkeypatch)
        monkeypatch.setattr(issue_typing, "TRIAL_LEAST", 6)
        untyped(
            repo,
            (301, "Empty file", CRASH),
            (302, "CSV", WISH),
            (303, "Thoughts", "What do we think of the exports?"),
        )
        tagged(repo)
        before = shown(client)
        numbers = lambda rows: sorted(row["number"] for row in rows)  # noqa: E731
        # No tag of these says what they are; the eight tagged ones are not among them.
        base = before["untyped"]
        assert base >= 3 and before["needs_you"] == [] and before["labels"] == []
        # One open issue stands under a User Story: the plan says it is an enhancement,
        # and no model is asked about it.
        assert before["by_story"] == 1 and before["plan_rule"] == {"tagged": 0, "bugs": 0}
        locked = item_of(repo, 44)
        with repo.sessions() as db:
            assert issue_types.said(db, locked.project_id, [locked])[locked.id] == (
                "enhancement",
                "user story",
            )
        # Two models are needed: without them nothing can be started, and it says why.
        assert (
            not before["plan"]["can_start"]
            and "judge of another maker" in (before["plan"]["why_not"])
        )
        assert post(client, P, "issue-types/runs").status_code == 409
        assert post(client, P, "review-settings", **SAVE).status_code == 200
        before = shown(client)
        plan = before["plan"]
        assert plan["can_start"] and plan["to_ask"] == base and plan["dollars"] is not None
        assert (plan["answer"]["model"], plan["judge"]["model"]) == ("analysis", "other")
        assert before["trial"]["candidates"] == 8 and not before["trial"]["trusted"]
        assert "No trial was run" in before["trial"]["why"]

        # A run before any trial: whatever the two say waits for the administrator.
        assert post(client, P, "issue-types/runs").status_code == 200
        said = {
            "CSV": {"other": {"type": "bug", "quote": WISH}},
            "Thoughts": {"type": "cannot_tell"},
        }
        run(repo, Readers(said))
        after = shown(client)
        assert after["run"]["state"] == "complete" and after["kept"] == 0
        mine = {
            row["number"]: row for row in after["needs_you"] if row["number"] in (301, 302, 303)
        }
        assert {number: row["why"] for number, row in mine.items()} == {
            301: "agreed",
            302: "differ",
            303: "unclear",
        }
        assert mine[301]["answer"] == "bug" and mine[301]["quote"]["found"]
        assert (mine[302]["answer"], mine[302]["second"]["answer"]) == ("enhancement", "bug")
        assert mine[302]["model"] == "analysis" and mine[302]["second"]["model"] == "other"
        assert item_of(repo, 301).type_confirmed is False and labels_sent(repo) == []
        # They are told in the one list of what needs the administrator.
        told = {
            row["key"]: row
            for row in client.get(f"/api/dashboard/projects/{P}/needs-you").json()["rows"]
        }
        assert told["issue_types"]["count"] == after["waiting"]
        assert (told["issue_types"]["view"], told["issue_types"]["anchor"]) == (
            "queue",
            "issue-types",
        )
        assert "issue_type_labels" not in told

        # The trial: the tagged issues, asked about without what says their type.
        assert post(client, P, "issue-types/runs", trial=True).status_code == 200
        trial = Readers()
        run(repo, trial)
        assert len(trial.asked) == 16
        for _model, issue in trial.asked:
            assert not issue["title"].lower().startswith("[bug]"), issue
            assert issue["labels"] in ([], ["area: export"]), issue
        found = shown(client)["trial"]
        assert (found["asked"], found["agreed"], found["right"], found["wrong"]) == (8, 8, 8, 0)
        assert found["trusted"] and found["run"]["state"] == "complete"
        assert not found["plan"]["can_start"]
        # Nothing of a trial is kept: the tagged issues are what they were.
        assert item_of(repo, 100).type_confirmed is False

        # What waited keeps waiting; on the administrator's word, the ones both agree
        # on are kept. Nothing goes to GitHub by that.
        token = client.get("/api/dashboard/session").json()["csrf_token"]
        kept = post(client, P, "issue-types/agreed")
        assert kept.status_code == 200 and kept.json()["kept"] >= 1, kept.text
        first = item_of(repo, 301)
        assert (first.execution_type, first.type_confirmed, first.type_by) == (
            "bug",
            True,
            "models",
        )
        assert labels_sent(repo) == []

        # A new issue, with the two trusted: its agreed answer is kept by itself.
        untyped(repo, (304, "Dark mode", "Add a dark theme to the console."))
        assert shown(client)["plan"]["to_ask"] == 1
        assert post(client, P, "issue-types/runs").status_code == 200
        run(repo, Readers())
        new = item_of(repo, 304)
        assert (new.execution_type, new.type_confirmed, new.type_by) == (
            "enhancement",
            True,
            "models",
        )
        with repo.sessions() as db:
            assert issue_types.said(db, new.project_id, [new])[new.id] == ("enhancement", "models")
        after = shown(client)
        assert 304 not in numbers(after["needs_you"]) and after["untyped"] < base + 1
        assert {301, 304} <= set(numbers(after["labels"])) and labels_sent(repo) == []

        # The administrator's own word about one the two differ on: its label follows.
        said_bug = client.post(
            f"/api/dashboard/projects/{P}/issue-types/{item_of(repo, 302).id}",
            json={"choice": "bug", "csrf_token": token},
        )
        assert said_bug.status_code == 200 and said_bug.json()["type"] == "bug", said_bug.text
        assert item_of(repo, 302).type_by == "administrator" and labels_sent(repo) == [302]
        # And one is set aside: it stays without a type and is not asked about again.
        aside = client.post(
            f"/api/dashboard/projects/{P}/issue-types/{item_of(repo, 303).id}",
            json={"choice": "aside", "csrf_token": token},
        )
        assert aside.status_code == 200 and aside.json()["type"] is None
        after = shown(client)
        assert not {302, 303} & set(numbers(after["needs_you"]))
        assert (
            client.post(
                f"/api/dashboard/projects/{P}/issue-types/{item_of(repo, 303).id}",
                json={"choice": "aside", "csrf_token": token},
            ).status_code
            == 409
        )

        # The batch: approved, the labels of what the two kept go to GitHub, once.
        batch = set(numbers(after["labels"]))
        sent = post(client, P, "issue-types/labels")
        assert sent.status_code == 200 and sent.json()["labels"] == len(batch)
        assert set(labels_sent(repo)) == batch | {302}
        assert shown(client)["labels"] == [] and shown(client)["kept"] == len(batch)
        assert item_of(repo, 304).type_by == "models_labelled"
        with repo.sessions() as db:
            assert issue_types.said(db, new.project_id, [item_of(repo, 304)])[new.id] == (
                "enhancement",
                "models",
            )
        assert post(client, P, "issue-types/labels").json()["labels"] == 0
    finally:
        client.close()


def test_a_trial_that_misses_too_often_keeps_every_answer_for_the_administrator(
    tmp_path: Path, monkeypatch: Any
) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        ready(repo, monkeypatch)
        monkeypatch.setattr(issue_typing, "TRIAL_LEAST", 6)
        assert post(client, P, "review-settings", **SAVE).status_code == 200
        # Two of the four tagged bugs read like a wish: both models say enhancement.
        tagged(repo, wrongly=2)
        assert post(client, P, "issue-types/runs", trial=True).status_code == 200
        run(repo, Readers())
        found = shown(client)["trial"]
        assert (found["agreed"], found["right"], found["wrong"]) == (8, 6, 2)
        assert found["error"] == 0.25 and not found["trusted"]
        assert "more than the 5% you accept" in found["why"]
        assert sorted(row["number"] for row in found["examples"]) == [100, 101]
        assert {(row["tag"], row["said"]) for row in found["examples"]} == {("bug", "enhancement")}

        untyped(repo, (305, "Dark mode", "Add a dark theme to the console."))
        assert post(client, P, "issue-types/runs").status_code == 200
        run(repo, Readers())
        assert item_of(repo, 305).type_confirmed is False
        row = next(row for row in shown(client)["needs_you"] if row["number"] == 305)
        assert (row["why"], row["answer"]) == ("agreed", "enhancement")
        # A passage that is not in the issue is not a reason, whatever the two say.
        untyped(repo, (306, "Slow", "The list takes ten seconds to load."))
        assert post(client, P, "issue-types/runs").status_code == 200
        run(repo, Readers({"Slow": {"type": "bug", "quote": "It crashes on load."}}))
        row = next(row for row in shown(client)["needs_you"] if row["number"] == 306)
        assert row["why"] == "unchecked" and not row["quote"]["found"]
        assert post(client, P, "issue-types/agreed").json()["kept"] >= 1
        assert item_of(repo, 305).type_by == "models" and not item_of(repo, 306).type_confirmed
    finally:
        client.close()


def test_the_plan_says_the_type_unless_a_tag_says_bug(tmp_path: Path, monkeypatch: Any) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        ready(repo, monkeypatch)
        locked = item_of(repo, 44)
        with repo.sessions.begin() as db:
            story = db.scalars(
                select(ProjectIssueStory.story_id).where(ProjectIssueStory.item_id == locked.id)
            ).one()
            # A second issue under the same User Story carries the bug label.
            other = db.get_one(BacklogItem, item_of(repo, 45).id)
            other.issue_labels = ["bug"]
            db.add(ProjectIssueStory(project_id=other.project_id, item_id=other.id, story_id=story))
        with repo.sessions() as db:
            found = issue_types.said(db, locked.project_id, [locked, item_of(repo, 45)])
        # The tag goes before the plan: a bug that still carries a link is a bug.
        assert found[locked.id] == ("enhancement", "user story")
        assert found[item_of(repo, 45).id] == ("bug", "label")
        seen = shown(client)
        assert seen["by_story"] == 1 and seen["plan_rule"] == {"tagged": 1, "bugs": 1}
        # The administrator's word goes before both.
        token = client.get("/api/dashboard/session").json()["csrf_token"]
        assert (
            client.post(
                f"/api/dashboard/projects/{P}/issue-types/{locked.id}",
                json={"choice": "bug", "csrf_token": token},
            ).status_code
            == 200
        )
        with repo.sessions() as db:
            assert issue_types.said(db, locked.project_id, [item_of(repo, 44)])[locked.id] == (
                "bug",
                "administrator",
            )
        assert shown(client)["by_story"] == 0
    finally:
        client.close()


def test_what_hides_a_tag() -> None:
    assert issue_typing.bare_title("[Bug] Login fails") == "Login fails"
    assert issue_typing.bare_title("bug(auth): login fails") == "login fails"
    assert issue_typing.bare_title("Feature: dark mode") == "dark mode"
    assert issue_typing.bare_title("Debugging the login") == "Debugging the login"
    item = BacklogItem(
        id=UUID(int=1),
        title="x",
        issue_labels=["bug", {"name": "type: enhancement"}, "kind/feature", "area: export", " P1 "],
    )
    assert issue_typing.other_labels(item) == ["area: export", "P1"]
