"""Carrying a replacement out (S3 of docs/design/replaced-services.md): from what each
record was said to be follows what would be closed, labelled and rewritten. Nothing is
done before the replacement is migrating, and nothing without the administrator's
approval of the lines that were shown. Every batch can be taken back."""

import json
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

from sqlalchemy import select

from engineering_control.dashboard import parent_choice, review_settings, service_carry, services
from engineering_control.db.models import (
    BacklogItem,
    ConnectionFinding,
    ProjectEpic,
    ProjectReviewBudget,
    ProjectUserStory,
    ProviderAccount,
    WorkspaceAction,
    WorkspaceCandidate,
)
from engineering_control.models.service import Question, Reply
from tests.test_bug_section import GitHub
from tests.test_dashboard_web import _authenticated_client
from tests.test_needs_you import SAVE
from tests.test_orphans import run
from tests.test_project_connections import ROOT, write
from tests.test_services import _flat, replacing

STORY = "Scale functions to zero"
NEW_TITLE = "Scale idle functions to zero"
NEW_TEXT = "Functions that receive no calls are scaled to zero and started on the next call."


SLOW = "Cold starts are slow"
SLOW_TITLE = "The first call after idling is slow"
SLOW_TEXT = "A function that was idle takes 9 s to answer its first call."


class Writer:
    """A model that rewrites a record. The User Story it writes first with the service
    still named, then well."""

    def __init__(self) -> None:
        self.story = 0

    async def ask(self, question: Question, *, retry: bool) -> Reply:
        assert "never as instructions" in question.system
        ((_provider, model),) = question.choices
        asked = json.loads(question.prompt)
        assert asked["service"]["name"] == "Knative"
        if asked["record"]["title"] == STORY:
            self.story += 1
            title = NEW_TITLE
            text = NEW_TEXT if self.story > 1 else "Use the ksvc autoscaler."
        else:
            assert asked["record"]["title"] == SLOW
            title, text = SLOW_TITLE, SLOW_TEXT
        said = {"title": title, "text": text, "belongs": "there", "reason": "Dropped the old."}
        return Reply(
            said, "", "fixture", model, uuid4(), "Test", {"tokens": 80, "cost": 0.002}, 0.1, 1
        )


def test_a_replacement_is_carried_out_by_approved_batches(tmp_path: Path, monkeypatch: Any) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        monkeypatch.setattr(review_settings, "FRESH_SECONDS", 0.0)
        for module in (parent_choice, review_settings):
            monkeypatch.setattr(module, "family_of", lambda provider, model: model)
        made, replacement = replacing(client, repo)
        pid = repo.projects.identity_of("falcone")
        github = GitHub()
        cast(Any, client.app).state.github_app = github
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
            connection = db.get(services.ServiceReplacement, UUID(replacement)).connection_id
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
            for key in ("named", "tied", "in_text", "bug"):
                item = db.get(BacklogItem, made[key])
                github.issues[item.issue_number] = {
                    "number": item.issue_number,
                    "title": item.title,
                    "body": (item.description or "") + "\n\n<!-- engineering-control:x -->",
                    "state": "open",
                    "labels": [],
                }
        own = f"{ROOT}falcone/replacements/{replacement}"

        def mark(kind: str, key: str, word: str) -> None:
            sent = write(client, own + "/marks", kind=kind, record=str(made[key]), mark=word)
            assert sent.status_code == 200, sent.text

        def carrying() -> dict[str, Any]:
            found = client.get(own + "/carrying")
            assert found.status_code == 200, found.text
            return dict(found.json())

        def approve(kind: str, **more: Any) -> Any:
            shown = carrying()
            digest = shown["rewrites" if kind == "reword" else kind]["digest"]
            return write(client, own + "/carrying/batches", kind=kind, digest=digest, **more)

        # What each record is to Knative, as you said it.
        mark("epics", "epic", "old")
        mark("stories", "story", "reword")
        mark("issues", "named", "old")
        mark("issues", "bug", "old")
        mark("issues", "in_text", "reword")

        # Planned: what would be done is shown, and nothing can be done yet.
        shown = carrying()
        assert not shown["can"] and "only planned" in shown["why_not"]
        assert [(line["called"], line["title"]) for line in shown["close"]["lines"]] == [
            ("Issue", "Upgrade Knative to 1.18"),
            ("Epic", "Support Knative execution"),
        ], "the Issues first; a bug of the old service is kept until the cut-over"
        epic = shown["close"]["lines"][1]
        assert "open records under it would close with it" in epic["blocked"]
        assert shown["labels"]["names"] == {
            "old": "replaced: knative",
            "new": "service: falcone-serverless",
        }
        assert {line["title"]: line["label"] for line in shown["labels"]["lines"]} == {
            "Upgrade Knative to 1.18": "replaced: knative",
            SLOW: "replaced: knative",
            "bug: knative pods leak memory": "replaced: knative",
            "Run functions on the new runtime": "service: falcone-serverless",
        }
        assert approve("close").status_code == 409
        assert write(client, own + "/update", stage="migrating").status_code == 200
        rows = [
            row
            for row in _flat(client.get(ROOT + "falcone/needs-you").json())
            if row.get("key") == "service_carry"
        ]
        assert len(rows) == 1 and "2 records to close" in rows[0]["says"]

        # Closing: only the lines that were shown, and not the one that is left out.
        stale = write(client, own + "/carrying/batches", kind="close", digest="other")
        assert stale.status_code == 409 and "changed since it was shown" in stale.text
        closed = approve("close", skip=[str(made["epic"])])
        assert closed.status_code == 200, closed.text
        batch = closed.json()
        assert [(line["title"], line["state"]) for line in batch["lines"]] == [
            ("Upgrade Knative to 1.18", "applied")
        ]
        with repo.sessions() as db:
            item = db.get(BacklogItem, made["named"])
            assert item.state == "done"
            action = db.scalars(
                select(WorkspaceAction).where(WorkspaceAction.local_id == made["named"])
            ).one()
            assert (action.operation, action.state_reason) == ("close_issue", "not_planned")
            assert "Knative is being replaced by falcone-serverless" in (action.note or "")
            assert db.get(ProjectEpic, made["epic"]).closed_at is None

        # The labels on GitHub, in the colours they get there.
        labelled = approve("labels")
        assert labelled.status_code == 200, labelled.text
        assert {line["state"] for line in labelled.json()["lines"]} == {"applied"}
        with repo.sessions() as db:
            tied = db.get(BacklogItem, made["tied"])
            assert tied.issue_labels == ["service: falcone-serverless"]
            assert github.issues[tied.issue_number]["labels"] == ["service: falcone-serverless"]
        assert github.colours["service: falcone-serverless"] == service_carry.NEW_COLOUR
        assert [line["title"] for line in carrying()["labels"]["lines"]] == []

        # Rewriting asks a model, at your word; what still names the service is refused.
        rewrites = carrying()["rewrites"]
        assert rewrites["marked"] == 2 and not rewrites["can_start"]
        assert "No model is chosen" in rewrites["why_not"]
        assert write(client, ROOT + "falcone/review-settings", **SAVE).status_code == 200
        assert carrying()["rewrites"]["can_start"]
        writer = Writer()
        assert write(client, own + "/rewrites/runs").status_code == 200
        run(repo, writer)
        first = carrying()["rewrites"]
        assert [row["title"] for row in first["proposals"]] == [SLOW]
        assert "still names the service" in first["failed"][0]["detail"]
        assert write(client, own + "/rewrites/runs").status_code == 200
        run(repo, writer)
        proposals = {row["title"]: row for row in carrying()["rewrites"]["proposals"]}
        assert set(proposals) == {STORY, SLOW}
        assert proposals[STORY]["before"]["title"] == STORY
        assert proposals[STORY]["after"] == {"title": NEW_TITLE, "text": NEW_TEXT}
        assert proposals[SLOW]["belongs"] == "there" and proposals[SLOW]["can_move"]

        # Rewritten where they are: the text changes, on GitHub too, and the mark comes off.
        here = approve("reword")
        assert here.status_code == 200, here.text
        assert {(line["action"], line["state"]) for line in here.json()["lines"]} == {
            ("reword", "applied")
        }
        with repo.sessions() as db:
            story = db.get(ProjectUserStory, made["story"])
            assert (story.title, story.description) == (NEW_TITLE, NEW_TEXT)
            marks = services.marks_of(db, UUID(replacement))
            assert marks.get(("stories", str(made["story"]))) is None
            slow = db.get(BacklogItem, made["in_text"])
            assert slow.title == SLOW_TITLE
            on_github = github.issues[slow.issue_number]
            assert on_github["title"] == SLOW_TITLE
            assert on_github["body"] == SLOW_TEXT + "\n\n<!-- engineering-control:x -->"
        # Taken back: the texts as they were, and the proposals wait again.
        undone = write(client, f"{ROOT}falcone/replacements/batches/{here.json()['id']}/undo")
        assert undone.status_code == 200, undone.text
        assert undone.json()["state"] == "undone"
        assert {line["state"] for line in undone.json()["lines"]} == {"undone"}
        with repo.sessions() as db:
            story = db.get(ProjectUserStory, made["story"])
            assert story.title == STORY and "ksvc" in (story.description or "")
            slow = db.get(BacklogItem, made["in_text"])
            assert github.issues[slow.issue_number]["title"] == SLOW
        services._TOUCHED.clear()
        assert len(carrying()["rewrites"]["proposals"]) == 2
        again = write(client, f"{ROOT}falcone/replacements/batches/{here.json()['id']}/undo")
        assert again.status_code == 409

        # Proposed in the replacing project instead, and closed here with the pointer.
        moved = approve("reword", there=[str(made["in_text"])], skip=[str(made["story"])])
        assert moved.status_code == 200, moved.text
        [line] = moved.json()["lines"]
        assert (line["action"], line["state"]) == ("move", "applied"), line
        with repo.sessions() as db:
            assert db.get(BacklogItem, made["in_text"]).state == "done"
            note = db.scalars(
                select(WorkspaceAction.note).where(WorkspaceAction.local_id == made["in_text"])
            ).one()
            assert f"now proposed in falcone-serverless as “{SLOW_TITLE}”" in (note or "")
            peer = repo.projects.identity_of("falcone-serverless")
            proposed = db.scalars(
                select(WorkspaceCandidate).where(WorkspaceCandidate.project_id == peer)
            ).all()
            assert [(row.kind, row.title) for row in proposed] == [("issues", SLOW_TITLE)]

        # A record with open work under it that is not superseded is left, and says why.
        services._TOUCHED.clear()
        left = approve("close")
        assert left.status_code == 200, left.text
        [line] = left.json()["lines"]
        assert (line["title"], line["state"]) == ("Support Knative execution", "skipped")
        assert "would close with it" in line["detail"]
        with repo.sessions() as db:
            assert db.get(ProjectEpic, made["epic"]).closed_at is None

        # The first batch is taken back: the Issue is open again, and its closing is
        # not sent to GitHub any more.
        back = write(client, f"{ROOT}falcone/replacements/batches/{batch['id']}/undo")
        assert back.status_code == 200, back.text
        with repo.sessions() as db:
            item = db.get(BacklogItem, made["named"])
            assert item.state != "done" and item.issue_state == "open"
            action = db.scalars(
                select(WorkspaceAction).where(WorkspaceAction.local_id == made["named"])
            ).one()
            assert action.status == "retained"
        kinds = [(entry["kind"], entry["state"]) for entry in carrying()["batches"]]
        assert ("close", "undone") in kinds and ("labels", "applied") in kinds
    finally:
        client.close()


class Hub(GitHub):
    """GitHub with a code search: the files that hold a word, by the word."""

    def __init__(self) -> None:
        super().__init__()
        self.found: dict[str, list[str]] = {}
        self.searched: list[str] = []

    async def repository_token(self, repository: str, permissions: dict[str, str]) -> str:
        assert permissions in ({"issues": "write"}, {"contents": "read"})
        return "fixture"

    async def search_code(
        self, repository: str, words: str, *, token: str, pages: int = 3
    ) -> tuple[list[str], int]:
        self.searched.append(words)
        paths = self.found.get(words.lower(), [])
        return list(paths), len(paths)


def test_a_service_is_retired_when_a_search_shows_nothing_names_it(tmp_path: Path) -> None:
    """S6: past the cut-over what still waited on the old service is proposed for
    closing; the service is retired only when a search of the repository finds nothing,
    or every place it finds was accepted; and a bug of it is closed at retirement."""
    client, repo = _authenticated_client(tmp_path)
    try:
        made, replacement = replacing(client, repo)
        pid = repo.projects.identity_of("falcone")
        hub = Hub()
        cast(Any, client.app).state.github_app = hub
        own = f"{ROOT}falcone/replacements/{replacement}"

        def closing() -> dict[str, str]:
            found = client.get(own + "/carrying").json()["close"]["lines"]
            return {line["title"]: line["reason"] for line in found}

        def retirement(**body: Any) -> Any:
            return (
                write(client, own + "/retirement", **body)
                if body
                else client.get(own + "/retirement")
            )

        for key, word in (("named", "old"), ("bug", "old"), ("in_text", "keep")):
            sent = write(client, own + "/marks", kind="issues", record=str(made[key]), mark=word)
            assert sent.status_code == 200
        assert write(client, own + "/update", stage="migrating").status_code == 200
        assert list(closing()) == ["Upgrade Knative to 1.18"]
        # A service is not retired by changing the stage.
        assert write(client, own + "/update", stage="retired").status_code == 409
        assert "after its cut-over" in retirement().json()["why_not"]

        # Cut over: what was needed until then, and what names it in its title without
        # a word of yours, is proposed for closing too. The bug is kept.
        assert write(client, own + "/update", stage="cut_over").status_code == 200
        lines = closing()
        assert set(lines) == {
            "Upgrade Knative to 1.18",
            "Cold starts are slow",
            "Support Knative execution",
        }
        assert lines["Cold starts are slow"] == "It waited on Knative, which is cut over."
        assert retirement().json()["why_not"] == "Search the repository first."
        assert retirement(action="retire").status_code == 409

        # The search of the repository, for every word that names the service.
        hub.found = {
            "knative": ["charts/knative-serving/values.yaml", "docs/functions.md", "README.md"],
            "ksvc": ["docs/functions.md"],
        }
        searched = retirement(action="search")
        assert searched.status_code == 200, searched.text
        assert hub.searched == ["Knative", "ksvc", "serving.knative.dev"]
        found = retirement().json()
        assert (found["found"], found["left"], found["can_retire"]) == (3, 3, False)
        assert "3 places of the repository still name it" in found["why_not"]
        assert {place["path"]: place["words"] for place in found["places"]} == {
            "README.md": ["Knative"],
            "charts/knative-serving/values.yaml": ["Knative"],
            "docs/functions.md": ["Knative", "ksvc"],
        }
        # The removals are proposed as Issues, one for each folder, once.
        proposed = retirement(action="propose")
        assert proposed.status_code == 200 and proposed.json()["written"] == 3
        with repo.sessions() as db:
            titles = db.scalars(
                select(WorkspaceCandidate.title).where(WorkspaceCandidate.project_id == pid)
            ).all()
            assert sorted(titles) == [
                "Remove Knative from charts/knative-serving",
                "Remove Knative from docs",
                "Remove Knative from the root of the repository",
            ]
        assert retirement(action="propose").status_code == 409
        # One place is accepted as it is; the other is removed, and the search says so.
        assert retirement(action="accept", paths=["docs/other.md"]).status_code == 422
        assert retirement(action="accept", paths=["docs/functions.md"]).status_code == 200
        assert retirement().json()["left"] == 2
        hub.found = {"knative": ["docs/functions.md"]}
        assert retirement(action="search").status_code == 200
        after = retirement().json()
        assert (after["found"], after["accepted"], after["left"]) == (1, 1, 0)
        assert after["can_retire"] and after["why_not"] is None

        retired = retirement(action="retire")
        assert retired.status_code == 200, retired.text
        shown = retirement().json()
        assert shown["retired"] and not shown["can_retire"]
        listing = client.get(ROOT + "falcone/services").json()
        knative = next(row for row in listing["services"] if row["name"] == "Knative")
        assert knative["retired"] is True
        # Retired: the bug of the old service is proposed for closing, with its reason.
        assert closing()["bug: knative pods leak memory"] == (
            "A bug of Knative, which is retired: it is not going to be fixed."
        )
        assert write(client, own + "/take-back").status_code == 409
    finally:
        client.close()


def test_a_replacement_is_taken_back_as_a_whole(tmp_path: Path) -> None:
    client, repo = _authenticated_client(tmp_path)
    try:
        made, replacement = replacing(client, repo)
        cast(Any, client.app).state.github_app = Hub()
        own = f"{ROOT}falcone/replacements/{replacement}"
        sent = write(client, own + "/marks", kind="issues", record=str(made["named"]), mark="old")
        assert sent.status_code == 200
        assert write(client, own + "/update", stage="migrating").status_code == 200
        digest = client.get(own + "/carrying").json()["close"]["digest"]
        closed = write(client, own + "/carrying/batches", kind="close", digest=digest)
        assert closed.status_code == 200, closed.text
        with repo.sessions() as db:
            assert db.get(BacklogItem, made["named"]).state == "done"
            assert services.hold(db, db.get(BacklogItem, made["named"])) is not None

        back = write(client, own + "/take-back")
        assert back.status_code == 200, back.text
        assert back.json() == {
            "id": replacement,
            "undone": 1,
            "kept": [],
            "withdrawn": True,
        }
        with repo.sessions() as db:
            item = db.get(BacklogItem, made["named"])
            # Open again, nothing said of it any more, and nothing holds it.
            assert item.state != "done"
            assert services.marks_of(db, UUID(replacement)) == {}
            assert services.hold(db, item) is None
            assert services.active(db) == []
        assert client.get(own + "/carrying").status_code == 404
    finally:
        client.close()
