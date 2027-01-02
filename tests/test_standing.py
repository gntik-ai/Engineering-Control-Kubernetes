"""A project may let the supervisor work on it by itself: its tools hold at once where the
project says so, the platform gives it a turn of its own for what waits, and a few things
the platform does by rule with no model."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from engineering_control.dashboard.project_records import ProjectRecords
from engineering_control.dashboard.without_asking import AUTONOMY, WithoutAsking
from engineering_control.db.models import (
    BacklogItem,
    BugRecord,
    ConnectionFinding,
    ProjectConnection,
    ProjectEpic,
    ProjectRecord,
    ProjectSection,
    ProjectStoryEpic,
    ProjectUserStory,
    SandboxRun,
    StoryDelivery,
    SupervisorAction,
    SupervisorIncident,
    SupervisorMessage,
)
from engineering_control.supervisor import by_rule, definition, queue_making, standing
from tests.test_operations import site  # noqa: F401 - ``site`` is a fixture
from tests.test_supervisor import (  # noqa: F401 - ``world`` is a fixture
    _claude_said,
    _log,
    _ran,
    world,
)

PROJECT = "falcone-workflow"


def _let(site: Any, **settings: bool) -> None:  # noqa: F811
    WithoutAsking(site.sessions).save(
        PROJECT, publish_unasked=False, merge_unasked=None, **settings
    )


def _project(site: Any) -> UUID:  # noqa: F811
    with site.sessions() as db:
        return db.scalars(select(ProjectRecord.id).where(ProjectRecord.name == PROJECT)).one()


def _a_bug(site: Any, *, severity: str | None = "high") -> UUID:  # noqa: F811
    """Make the project's one issue a bug whose fix can start."""
    with site.sessions.begin() as db:
        item = db.get_one(BacklogItem, site.item_id)
        item.issue_labels, item.issue_state = ["bug"], "open"
        bugs = db.scalars(
            select(ProjectSection).where(
                ProjectSection.project_id == item.project_id, ProjectSection.key == "bugs"
            )
        ).one()
        bugs.flow_key = "fix-bug"
        if severity:
            db.add(
                BugRecord(
                    project_id=item.project_id,
                    item_id=item.id,
                    severity=severity,
                    confirmed_at=datetime.now(UTC),
                )
            )
        return item.id


def _standing(site: Any) -> list[SupervisorIncident]:  # noqa: F811
    with site.sessions() as db:
        return list(
            db.scalars(
                select(SupervisorIncident)
                .where(SupervisorIncident.kind == standing.KIND)
                .order_by(SupervisorIncident.created_at)
            )
        )


# --- the switches ------------------------------------------------------------------------


def test_what_the_supervisor_may_do_by_itself_is_off_until_said_and_kept(site: Any) -> None:  # noqa: F811
    settings = WithoutAsking(site.sessions)
    assert not any(settings.of(PROJECT)[name] for name in AUTONOMY)
    saved = settings.save(
        PROJECT, publish_unasked=False, merge_unasked=None, work_unasked=True, start_unasked=True
    )
    assert saved["work_unasked"] and saved["start_unasked"] and not saved["bug_unasked"]
    # A save that does not speak of them leaves them as they stand.
    again = settings.save(PROJECT, publish_unasked=True, merge_unasked=True)
    assert again["work_unasked"] and again["start_unasked"] and again["publish_unasked"]
    assert (
        settings.save(PROJECT, publish_unasked=True, merge_unasked=True, work_unasked=False)[
            "work_unasked"
        ]
        is False
    )
    with pytest.raises(TypeError):
        settings.save(PROJECT, publish_unasked=False, merge_unasked=None, anything=True)


def test_a_stored_prompt_that_was_the_platforms_own_follows_the_new_one() -> None:
    former, until_closing = definition.FORMER_PROMPTS
    assert "only when the administrator asked for it" in former
    assert "What stays the administrator's" not in until_closing
    for stored in (former, until_closing):
        assert definition.current_prompt(stored + "\n") == definition.DEFAULT_PROMPT
    assert "in a project that lets you work by yourself" in definition.DEFAULT_PROMPT
    assert definition.current_prompt("My own words.") == "My own words."
    # And the skill that said a queue is started only when asked says the same now.
    own = {skill["key"]: skill for skill in definition.DEFAULT_SKILLS}["order-a-queue"]
    stored = [{"key": "order-a-queue", "body": definition.FORMER_BODIES["order-a-queue"][-1]}]
    assert definition.current_skills(stored)[0]["body"] == own["body"]
    assert "lets you start work by yourself" in own["body"]


# --- the tools ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_queue_is_started_at_once_only_where_the_project_lets_the_supervisor(
    site: Any,  # noqa: F811
) -> None:
    with site.sessions.begin() as db:
        db.get_one(BacklogItem, site.item_id).issue_labels = ["enhancement"]
    made = queue_making.make(
        site.sessions,
        site.queues,
        PROJECT,
        name="Next",
        reason="It is the one open issue.",
        entries=[(site.item_id, "The only one.")],
    )
    queue = made["queues"][0]["queue"]
    turn, token = await site.running_turn("Start the queue.")
    assert site.definitions.current()["tools"]["start_queue"]["mode"] == "confirm"
    said, error = site.call(turn, token, "start_queue", queue=queue, reason="It is ready.")
    assert not error and "Not done" in said and "confirm this kind of action yourself" in said
    assert site.queues.get(UUID(queue))["state"] == "draft"

    _let(site, start_unasked=True)
    said, error = site.call(turn, token, "start_queue", queue=queue, reason="It is ready.")
    assert not error and said.startswith("Done: Start the queue")
    assert site.queues.get(UUID(queue))["state"] == "running"
    assert [a.outcome for a in site.actions() if a.tool == "start_queue"] == ["pending", "applied"]


class _Labels:
    """GitHub, as far as labelling an issue goes."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int, dict[str, str], list[str]]] = []

    async def repository_token(self, repository: str, permissions: dict[str, str]) -> str:
        assert permissions == {"issues": "write"}
        return "token"

    async def revoke(self, token: str) -> None:
        assert token == "token"  # noqa: S105

    async def label_workspace_issue(
        self, repository: str, number: int, *, token: str, add: dict[str, str], remove: list[str]
    ) -> list[str]:
        self.calls.append((repository, number, add, remove))
        return ["bug", *add]


@pytest.mark.asyncio
async def test_the_supervisor_gives_a_bug_its_severity_where_the_project_lets_it(
    site: Any,  # noqa: F811
) -> None:
    bug = _a_bug(site, severity=None)
    turn, token = await site.running_turn("Rate the bug.")
    rate = {"project": PROJECT, "item": str(bug), "severity": "high", "reason": "Nobody signs in."}
    said, error = site.call(turn, token, "rate_bug", **rate, confidence="high")
    assert not error and "Not done" in said and "confirms the bug" in said
    with site.sessions() as db:
        assert db.scalar(select(BugRecord).where(BugRecord.item_id == bug)) is None

    said, _ = site.call(turn, token, "rate_bug", **rate, confidence="medium")
    assert "Not done" in said and "not sure" in said
    _let(site, bug_unasked=True)
    # What it cannot tell waits all the same, whatever the project lets it do.
    said, _ = site.call(turn, token, "rate_bug", **rate, confidence="low")
    assert "Not done" in said and "not sure (confidence: low)" in said
    said, error = site.call(turn, token, "rate_bug", **rate, confidence="high")
    assert not error and said.startswith("Done: Give the bug")
    with site.sessions() as db:
        record = db.scalars(select(BugRecord).where(BugRecord.item_id == bug)).one()
        assert record.severity == "high" and record.confirmed_at is not None
    applied = [a for a in site.actions(outcome="applied") if a.tool == "rate_bug"]
    assert [a.result["label"] for a in applied] == ["waits"]

    # Its label is written to GitHub by the one that holds the GitHub App, once.
    github = _Labels()
    assert await site.toolbox.label_rated(github) == 1  # type: ignore[arg-type]
    ((_repository, number, add, remove),) = github.calls
    assert number == 11 and list(add) == ["severity: high"]
    assert remove == ["severity: critical", "severity: medium", "severity: low"]
    with site.sessions() as db:
        assert db.get_one(BacklogItem, bug).issue_labels == ["bug", "severity: high"]
    assert await site.toolbox.label_rated(github) == 0  # type: ignore[arg-type]
    assert len(github.calls) == 1
    # With no GitHub App at hand nothing is written, and nothing fails.
    assert await site.toolbox.label_rated() == 0


@pytest.mark.asyncio
async def test_a_bug_that_looks_like_an_open_one_still_waits_for_the_administrator(
    site: Any,  # noqa: F811
) -> None:
    _a_bug(site)
    _let(site, bug_unasked=True)
    turn, token = await site.running_turn("Report it.")
    said, error = site.call(
        turn,
        token,
        "report_bug",
        project=PROJECT,
        title="Signing in fails when the cookie expired",
        happens="The sign-in page answers 500 when the cookie has expired.",
        reason="Seen in the run.",
    )
    assert not error and "Not done" in said, said
    said, error = site.call(
        turn,
        token,
        "report_bug",
        project=PROJECT,
        title="The export writes an empty file for a table of one row",
        happens="A table with one row is exported as a file with a header and nothing else.",
        reason="Seen while the fix was verified.",
    )
    assert not error and said.startswith("Done: Report a bug")


# --- the standing order ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_platform_gives_the_supervisor_a_turn_for_what_waits(site: Any) -> None:  # noqa: F811
    _a_bug(site)
    now = datetime.now(UTC)
    # Nothing is asked where the project did not say that the supervisor works by itself.
    site.operations.watch(now)
    assert _standing(site) == []

    _let(site, work_unasked=True, start_unasked=True)
    site.operations.watch(now + timedelta(minutes=1))
    (incident,) = _standing(site)
    assert incident.state == "open" and incident.facts["project"] == PROJECT
    assert incident.facts["reasons"] == ["1 bug(s) can be fixed and are in no queue"]
    assert incident.summary.startswith("Work on Falcone workflow by itself: 1 bug(s)")
    # It is no trouble: nothing of it is in the administrator's inbox.
    assert [e for e in site.toolbox.inbox_entries() if e["kind"] == "incident"] == []
    # One turn an hour: the next look opens nothing more.
    site.operations.watch(now + timedelta(minutes=30))
    assert len(_standing(site)) == 1

    turn_id = site.operations.dispatch(now + timedelta(minutes=2))
    assert turn_id is not None
    turn = site.turns()[-1]
    assert turn.data["standing"] == PROJECT and turn.data["incidents"] == [str(incident.id)]
    with site.sessions() as db:
        told = db.scalar(select(SupervisorMessage).where(SupervisorMessage.run_id == turn_id))
    assert told.text.startswith("The platform gave the supervisor a turn of its own:")
    await site.launcher.tick()
    prompt = site.job()["commands"][0]["stdin"]
    assert standing.INSTRUCTIONS.splitlines()[0][:80] in prompt
    assert f"Incident {incident.id}. Project: {PROJECT}." in prompt
    assert '"bugs_ready": [' in prompt and '"severity": "high"' in prompt
    assert '"start_unasked": true' in prompt and '"room": null' in prompt

    # The turn ends; what it said closes the incident.
    site.fake.finish(_log([_ran("agent", _claude_said("Made a queue of the bug and started it."))]))
    await site.launcher.tick()
    await site.launcher.tick()
    site.operations.settle()
    (incident,) = _standing(site)
    assert incident.state == "handled"
    assert incident.diagnosis == "Made a queue of the bug and started it."

    # The same state of things is not put before it again within a day; after it, it is.
    site.operations.watch(now + timedelta(hours=3))
    assert len(_standing(site)) == 1
    site.operations.watch(now + timedelta(hours=25))
    assert len(_standing(site)) == 2


def test_a_bug_whose_fix_failed_does_not_hold_the_other_work_back(site: Any) -> None:  # noqa: F811
    """On live one bug stood between Falcone and 669 issues that were ready: its fix had
    failed twice on what only the administrator can give, so no queue was made of it, and
    because it still waited for its fix, none was made of anything else either."""
    bug = _a_bug(site)
    with site.sessions.begin() as db:
        item = db.get_one(BacklogItem, bug)
        db.add(
            BacklogItem(
                project_id=item.project_id,
                section_id=item.section_id,
                title="Show the size of an export before it is made",
                source="github",
                state=item.state,
                issue_number=31,
                issue_state="open",
                issue_labels=["enhancement"],
            )
        )
    now = datetime.now(UTC)

    def read_now() -> dict[str, Any]:
        with site.sessions() as db:
            return standing.survey(db, db.get_one(ProjectRecord, _project(site)), now)

    # A bug nobody tried yet comes first: the enhancement waits for it.
    read = read_now()
    assert read["bugs_ready_count"] == 1 and read["bugs_untried_count"] == 1
    assert read["enhancements_ready_count"] == 1
    assert "fix_failed" not in read["bugs_ready"][0]
    assert standing.calls_for(read, now) == ["1 bug(s) can be fixed and are in no queue"]
    before = standing.signature(read)

    # Its fix failed, twice: it is still a bug that can be fixed, and said to have failed.
    for _ in range(2):
        run = site.runs.start_item(bug, toolchain={})
        with site.sessions.begin() as db:
            db.get_one(SandboxRun, UUID(run["id"])).state = "failed"
    read = read_now()
    assert read["bugs_ready_count"] == 1 and read["bugs_untried_count"] == 0
    assert read["bugs_ready"][0]["fix_failed"] == 2
    assert standing.calls_for(read, now) == [
        "1 bug(s) can be fixed and are in no queue",
        "1 enhancement(s) are ready",
    ]
    # That is another state of things than the one a turn was given for before.
    assert standing.signature(read) != before
    # The order says what to do with such a bug, and that the rest goes on.
    assert '"fix_failed"' in standing.INSTRUCTIONS
    assert "does not hold the other work back" in standing.INSTRUCTIONS


def test_what_the_supervisor_skipped_and_github_still_shows_open_is_put_before_it(
    site: Any,  # noqa: F811
) -> None:
    """On live three bugs of Falcone were skipped as done on main, and their issues stood
    open on GitHub: setting an issue aside says nothing there."""
    with site.sessions.begin() as db:
        item = db.get_one(BacklogItem, site.item_id)
        item.issue_labels, item.issue_state, item.state = ["bug"], "open", "skipped"
        item.facts = {
            **(item.facts or {}),
            "skipped_by": "supervisor",
            "skipped_reason": "Pull request #2097 of #1056 brought the patched driver to main.",
        }
        for number, state, by in ((41, "open", "administrator"), (42, "closed", "supervisor")):
            db.add(
                BacklogItem(
                    project_id=item.project_id,
                    section_id=item.section_id,
                    title=f"Set aside, {number}",
                    source="github",
                    state="skipped",
                    issue_number=number,
                    issue_state=state,
                    issue_labels=["bug"],
                    facts={"skipped_by": by, "skipped_reason": "Not now."},
                )
            )
    now = datetime.now(UTC)
    with site.sessions() as db:
        read = standing.survey(db, db.get_one(ProjectRecord, _project(site)), now)
    # Only what the supervisor itself set aside, and only while GitHub shows it open.
    (entry,) = read["skipped_open"]
    assert read["skipped_open_count"] == 1 and entry["item"] == str(site.item_id)
    assert "Pull request #2097" in entry["skipped_because"]
    assert standing.calls_for(read, now) == ["1 issue(s) it skipped are open on GitHub"]
    assert standing.signature(read) != standing.signature({**read, "skipped_open_count": 0})
    assert '"skipped_open"' in standing.INSTRUCTIONS and "close_issue" in standing.INSTRUCTIONS


def test_the_survey_reads_what_waits_and_says_why_it_calls_for_a_turn(site: Any) -> None:  # noqa: F811
    with site.sessions.begin() as db:
        item = db.get_one(BacklogItem, site.item_id)
        item.issue_labels, item.issue_state = ["enhancement"], "open"
        db.add(
            BacklogItem(
                project_id=item.project_id,
                title="Nobody said what this is",
                source="github",
                state="proposed",
                issue_number=12,
                issue_state="open",
                issue_labels=[],
            )
        )
    now = datetime.now(UTC)
    with site.sessions() as db:
        project = db.get_one(ProjectRecord, _project(site))
        read = standing.survey(db, project, now)
    assert read["enhancements_ready_count"] == 1 and read["bugs_ready_count"] == 0
    assert [entry["issue"] for entry in read["unrouted"]] == [12]
    assert [entry["issue"] for entry in read["untyped"]] == [12]
    assert read["room"] is None and read["paused_runs"] == [] and read["queues"] == []
    assert standing.calls_for(read, now) == [
        "1 issue(s) are in no section",
        "1 enhancement(s) are ready",
    ]
    # Where the budgets leave no room, nothing that would start work calls for a turn.
    assert standing.calls_for({**read, "room": "The budget allows 1 at the same time."}, now) == [
        "1 issue(s) are in no section"
    ]
    # A run the supervisor paused is its own to settle, once it has stood a while.
    run = site.runs.start_item(site.item_id, toolchain={})
    site.runs.pause(UUID(run["id"]), why="The change holds a driver upgrade.", by="supervisor")
    with site.sessions() as db:
        project = db.get_one(ProjectRecord, _project(site))
        read = standing.survey(db, project, now)
    (paused,) = read["paused_runs"]
    assert paused["by"] == "supervisor" and "driver upgrade" in paused["why"]
    assert "1 run(s) it paused stand" not in standing.calls_for(read, now)
    assert "1 run(s) it paused stand" in standing.calls_for(read, now + timedelta(minutes=11))
    # The same state of things has the same mark, and a different one another.
    assert standing.signature(read) == standing.signature(dict(read))
    assert standing.signature(read) != standing.signature({**read, "paused_runs": []})


def test_work_a_connection_ties_to_another_project_is_named_with_how_it_stands(site: Any) -> None:  # noqa: F811
    ProjectRecords(site.sessions).create(
        name="falcone-serverless",
        display_name="Falcone serverless",
        repository="gntik-ai/falcone-serverless",
        default_branch="main",
    )
    with site.sessions.begin() as db:
        here = db.get_one(BacklogItem, site.item_id)
        here.issue_state = "open"
        peer = db.scalars(
            select(ProjectRecord).where(ProjectRecord.name == "falcone-serverless")
        ).one()
        there = BacklogItem(
            project_id=peer.id,
            title="Run functions in a sandbox",
            source="github",
            state="done",
            issue_number=7,
            issue_state="closed",
        )
        first, second = sorted([here.project_id, peer.id])
        connection = ProjectConnection(first_id=first, second_id=second, owner_id=here.project_id)
        db.add_all([there, connection])
        db.flush()
        db.add(
            ConnectionFinding(
                connection_id=connection.id,
                identity="a" * 32,
                fingerprint="b" * 32,
                source_project=here.project_id,
                source_kind="issues",
                source_id=here.id,
                target_kind="issues",
                target_id=there.id,
                action="link",
                origin="model",
                status="approved",
            )
        )
    with site.sessions() as db:
        project = db.get_one(ProjectRecord, _project(site))
        (tied,) = standing.connected(db, project)
    assert tied["issue"] == 11
    assert tied["tied_to"] == {
        "project": "falcone-serverless",
        "title": "Run functions in a sandbox",
        "issue": 7,
        "stands": "done",
    }


# --- what the platform does by rule ------------------------------------------------------


def test_by_rule_issues_are_accepted_enhancements_routed_and_what_is_finished_closed(
    site: Any,  # noqa: F811
) -> None:
    project_id = _project(site)
    with site.sessions.begin() as db:
        item = db.get_one(BacklogItem, site.item_id)
        item.issue_labels, item.issue_state, item.section_id = ["enhancement"], "open", None
        item.routed_by = None
        untyped = BacklogItem(
            project_id=project_id,
            title="Nobody said what this is",
            source="github",
            state="proposed",
            issue_number=12,
            issue_state="open",
            issue_labels=[],
        )
        delivered = ProjectUserStory(project_id=project_id, title="Sign in with a passkey")
        closed = ProjectUserStory(
            project_id=project_id, title="Sign out everywhere", closed_at=datetime.now(UTC)
        )
        open_story = ProjectUserStory(project_id=project_id, title="Remember the device")
        finished = ProjectEpic(project_id=project_id, title="Sessions")
        going = ProjectEpic(project_id=project_id, title="Devices")
        empty = ProjectEpic(project_id=project_id, title="Nothing under it yet")
        db.add_all([untyped, delivered, closed, open_story, finished, going, empty])
        db.flush()
        db.add_all(
            [
                ProjectStoryEpic(project_id=project_id, story_id=delivered.id, epic_id=finished.id),
                ProjectStoryEpic(project_id=project_id, story_id=closed.id, epic_id=finished.id),
                ProjectStoryEpic(project_id=project_id, story_id=open_story.id, epic_id=going.id),
                StoryDelivery(
                    project_id=project_id,
                    story_id=delivered.id,
                    state="delivered",
                    evidence={"linked": [{"number": 11, "strength": "full"}]},
                ),
            ]
        )
        ids = {
            "delivered": delivered.id,
            "open": open_story.id,
            "finished": finished.id,
            "going": going.id,
            "empty": empty.id,
            "untyped": untyped.id,
        }
    rules = by_rule.Rules(site.sessions)
    # Nothing is done where the project said nothing.
    assert rules.keep(force=True) == 0

    _let(site, accept_unasked=True, work_unasked=True, close_unasked=True)
    assert rules.keep(force=True) == 1
    with site.sessions() as db:
        item = db.get_one(BacklogItem, site.item_id)
        issues = db.scalars(
            select(ProjectSection).where(
                ProjectSection.project_id == project_id, ProjectSection.key == "issues"
            )
        ).one()
        # Accepted as it stands, and an enhancement in no section is in Issues.
        assert item.state == "accepted"
        assert (item.section_id, item.routed_by) == (issues.id, "platform")
        assert item.routing_reason == by_rule.ROUTED_BECAUSE
        # What nobody typed is accepted, and stays where it is for the supervisor.
        other = db.get_one(BacklogItem, ids["untyped"])
        assert (other.state, other.section_id) == ("accepted", None)
        # The delivered User Story is closed, and with it every story of its Epic is.
        assert db.get_one(ProjectUserStory, ids["delivered"]).closed_at is not None
        assert db.get_one(ProjectEpic, ids["finished"]).closed_at is not None
        # An Epic with an open User Story, and one with none at all, stay open.
        assert db.get_one(ProjectUserStory, ids["open"]).closed_at is None
        assert db.get_one(ProjectEpic, ids["going"]).closed_at is None
        assert db.get_one(ProjectEpic, ids["empty"]).closed_at is None
        (written,) = db.scalars(
            select(SupervisorIncident).where(SupervisorIncident.kind == by_rule.KIND)
        ).all()
    assert written.state == "handled" and written.closed_at is not None
    assert written.facts == {
        "project": PROJECT,
        "accepted": 2,
        "routed": 1,
        "sorted": 0,
        "unsorted": 0,
        "issues": 0,
        "stories": 1,
        "epics": 1,
    }
    assert "1 delivered User Story closed (Sign in with a passkey)" in written.summary
    assert "1 Epic closed, every User Story of it being closed (Sessions)" in written.summary
    # A second pass finds nothing left to do, and writes nothing.
    assert rules.keep(force=True) == 0
    # Within a few minutes the rules are not gone through again at all.
    assert rules.keep() == 0

    since = datetime.now(UTC) - timedelta(hours=1)
    assert by_rule.digest_lines(site.sessions, since) == [
        f"{PROJECT}, by rule: 2 issues accepted, 1 enhancements put in the section Issues, "
        "1 delivered User Stories closed, 1 finished Epics closed."
    ]
    # An import that finds no label for the issue keeps the section the rule chose.
    with site.sessions() as db:
        assert db.get_one(BacklogItem, site.item_id).routed_by == "platform"


@pytest.mark.asyncio
async def test_the_digest_says_what_the_supervisor_did_by_itself(site: Any) -> None:  # noqa: F811
    since = datetime.now(UTC) - timedelta(hours=1)
    assert standing.digest_lines(site.sessions, since) == []
    _a_bug(site, severity=None)
    _let(site, work_unasked=True, bug_unasked=True)
    turn, token = await site.running_turn("Rate the bug.")
    site.call(
        turn,
        token,
        "rate_bug",
        project=PROJECT,
        item=str(site.item_id),
        severity="low",
        confidence="high",
        reason="A blemish.",
    )
    # The bug waits only for its severity: that gave the supervisor a turn of its own.
    assert standing.digest_lines(site.sessions, since) == [
        "Falcone workflow, by itself: 1 turn(s) of its own; bugs rated 1."
    ]


def test_a_large_backlog_is_read_without_its_texts(site: Any) -> None:  # noqa: F811
    """The survey and the rules run in the launcher, which has little memory: on
    10 December it was ended for memory four times in two minutes, reading what was kept
    of each of Falcone's two thousand issues, text and all, to learn its type and day."""
    import tracemalloc

    from engineering_control.db.models import WorkspaceImport, WorkspaceSource

    project_id = _project(site)
    many, text = 1200, "A long report. " * 2000
    with site.sessions.begin() as db:
        if db.get(WorkspaceImport, project_id) is None:
            db.add(WorkspaceImport(project_id=project_id))
        first = db.get_one(BacklogItem, site.item_id)
        first.issue_labels, first.issue_state, first.section_id = [], "open", None
        for number in range(100, 100 + many):
            db.add(
                BacklogItem(
                    project_id=project_id,
                    title=f"Issue {number}",
                    source="github",
                    state="accepted",
                    issue_number=number,
                    issue_state="open",
                    issue_labels=[],
                    description=text,
                )
            )
            said = (
                {"issue_type": "Feature"}
                if number % 3 == 0
                else {"type": {"name": "Bug"}}
                if number % 3 == 1
                else {}
            )
            db.add(
                WorkspaceSource(
                    project_id=project_id,
                    key=f"issue:{number}",
                    kind="issue",
                    evidence={**said, "created_at": "2026-11-02T08:00:00Z", "body": text},
                )
            )
    _let(site, work_unasked=True)

    tracemalloc.start()
    with site.sessions.begin() as db:
        project = db.get_one(ProjectRecord, project_id)
        routed = by_rule.route(db, project)
    with site.sessions() as db:
        found = standing.survey(db, db.get_one(ProjectRecord, project_id))
    _now, most = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    # What GitHub calls a feature went to Issues; what it calls a bug, and what it calls
    # nothing, stayed.
    assert routed == many // 3
    assert found["enhancements_ready_count"] == many // 3
    assert found["untyped_count"] == many // 3 + 1
    # The texts alone are 30,000 characters for each of 1,200 issues, twice over.
    assert most < 24 * 1024 * 1024, f"{most / 1024 / 1024:.0f} MiB at the most"


async def test_a_routing_the_supervisor_is_fairly_sure_of_holds_where_the_project_lets_it(
    site: Any,  # noqa: F811
) -> None:
    """Asked on 10 December: the supervisor is to say by itself which section fits an
    issue. It had left 90 where they were, two sections being able to take them."""
    with site.sessions.begin() as db:
        item = db.get_one(BacklogItem, site.item_id)
        item.section_id, item.routed_by, item.issue_state = None, None, "open"
    turn, token = await site.running_turn("Sort the backlog.")
    why = "Work of the plan with a clear end; Enhancement could take it as well."

    def route(confidence: str) -> tuple[str, Any]:
        return site.call(
            turn,
            token,
            "route_item",
            item=str(site.item_id),
            section="issues",
            reason=why,
            confidence=confidence,
        )

    said, error = route("medium")
    assert not error and "Not done" in said and "not sure (confidence: medium)" in said
    _let(site, work_unasked=True)
    # What it cannot tell still waits, whatever the project says.
    said, error = route("low")
    assert not error and "Not done" in said and "not sure (confidence: low)" in said
    said, error = route("medium")
    assert not error and said.startswith("Done: Route")
    with site.sessions() as db:
        item = db.get_one(BacklogItem, site.item_id)
        assert item.routed_by == "supervisor" and item.routing_reason == why
        assert db.get_one(ProjectSection, item.section_id).key == "issues"


def test_sorting_goes_on_turn_after_turn_while_it_gets_somewhere(site: Any) -> None:  # noqa: F811
    project_id = _project(site)
    with site.sessions.begin() as db:
        first = db.get_one(BacklogItem, site.item_id)
        first.section_id, first.issue_state = None, "open"
        for number in range(200, 240):
            db.add(
                BacklogItem(
                    project_id=project_id,
                    title=f"Change request {number}",
                    source="github",
                    state="accepted",
                    issue_number=number,
                    issue_state="open",
                    issue_labels=[],
                )
            )
    _let(site, work_unasked=True)
    now = datetime.now(UTC)
    with site.sessions() as db:
        found = standing.survey(db, db.get_one(ProjectRecord, project_id), now)
    # Thirty are given to a turn, of the forty-one that stand in no section.
    assert found["unrouted_count"] == 41 and len(found["unrouted"]) == standing.SORTED_A_TURN

    site.operations.watch(now)
    (incident,) = _standing(site)
    assert incident.facts["unsorted"] == 41

    def ends() -> None:
        with site.sessions.begin() as db:
            for open_one in db.scalars(
                select(SupervisorIncident).where(SupervisorIncident.kind == standing.KIND)
            ):
                open_one.state = "handled"

    ends()
    # Nothing was sorted: the next turn is the next hour's, as for everything else.
    site.operations.watch(now + timedelta(minutes=15))
    assert len(_standing(site)) == 1

    with site.sessions.begin() as db:
        issues = db.scalars(
            select(ProjectSection).where(
                ProjectSection.project_id == project_id, ProjectSection.key == "issues"
            )
        ).one()
        for item in db.scalars(
            select(BacklogItem).where(BacklogItem.issue_number.between(200, 229))
        ):
            item.section_id, item.routed_by = issues.id, "supervisor"
    # Thirty were: the rest is given ten minutes after the last turn, and for sorting only.
    site.operations.watch(now + timedelta(minutes=21))
    incidents = _standing(site)
    assert len(incidents) == 2
    assert incidents[-1].facts["reasons"] == ["11 issue(s) are in no section"]
    assert incidents[-1].facts["unsorted"] == 11
    ends()
    # Not sooner than ten minutes after it.
    with site.sessions.begin() as db:
        db.get_one(BacklogItem, site.item_id).section_id = issues.id
        db.get_one(SupervisorIncident, incidents[-1].id).created_at = now + timedelta(minutes=21)
    site.operations.watch(now + timedelta(minutes=27))
    assert len(_standing(site)) == 2
    site.operations.watch(now + timedelta(minutes=33))
    assert len(_standing(site)) == 3


def test_the_ready_issues_no_turn_has_read_are_given_first(site: Any) -> None:  # noqa: F811
    """On 13 December a turn for falcone-serverless read the twelve oldest of the 153
    enhancements that were ready, found each waiting for something, and made no queue;
    the next turn was given the same twelve, and the campaign stood."""
    project_id = _project(site)
    with site.sessions.begin() as db:
        first = db.get_one(BacklogItem, site.item_id)
        first.issue_labels, first.issue_state = ["enhancement"], "open"
        for number in range(300, 329):
            db.add(
                BacklogItem(
                    project_id=project_id,
                    section_id=first.section_id,
                    title=f"Change request {number}",
                    source="github",
                    state="accepted",
                    issue_number=number,
                    issue_state="open",
                    issue_labels=["enhancement"],
                )
            )
    _let(site, work_unasked=True)
    now = datetime.now(UTC)

    def ends(at: datetime) -> None:
        with site.sessions.begin() as db:
            for open_one in db.scalars(
                select(SupervisorIncident).where(
                    SupervisorIncident.kind == standing.KIND,
                    SupervisorIncident.state == "open",
                )
            ):
                open_one.state, open_one.created_at = "handled", at

    site.operations.watch(now)
    (one,) = _standing(site)
    assert one.facts["reasons"] == ["30 enhancement(s) are ready"]
    assert one.facts["unread"] == 30 and len(one.facts["listed"]) == standing.LISTED
    with site.sessions() as db:
        project = db.get_one(ProjectRecord, project_id)
        # The turn is given the ones that were written down for it, not the ones after.
        given = standing.survey(db, project, now, apart=one.id)
        after = standing.survey(db, project, now)
    assert [entry["item"] for entry in given["enhancements_ready"]] == one.facts["listed"]
    assert given["enhancements_unread_count"] == 30 and after["enhancements_unread_count"] == 18
    assert not {entry["item"] for entry in after["enhancements_ready"]} & set(one.facts["listed"])
    ends(now)

    # It made no queue: the next twelve follow ten minutes after, and not sooner.
    site.operations.watch(now + timedelta(minutes=6))
    assert len(_standing(site)) == 1
    site.operations.watch(now + timedelta(minutes=12))
    one, two = _standing(site)
    assert two.facts["reasons"] == ["30 enhancement(s) are ready"] and two.facts["unread"] == 18
    assert not set(two.facts["listed"]) & set(one.facts["listed"])
    ends(now + timedelta(minutes=12))
    site.operations.watch(now + timedelta(minutes=24))
    assert len(_standing(site)) == 3
    ends(now + timedelta(minutes=24))
    three = _standing(site)[-1]
    assert three.facts["unread"] == 6
    # The six it had not read stand first; the list is filled with ones it had.
    read_before = set(one.facts["listed"]) | set(two.facts["listed"])
    assert not set(three.facts["listed"][:6]) & read_before
    assert set(three.facts["listed"][6:]) <= read_before

    # Every one was read and left: nothing calls for a turn, the next hour's neither.
    site.operations.watch(now + timedelta(minutes=36))
    site.operations.watch(now + timedelta(minutes=90))
    assert len(_standing(site)) == 3
    with site.sessions() as db:
        left = standing.survey(db, db.get_one(ProjectRecord, project_id), now)
    assert left["enhancements_ready_count"] == 30 and left["enhancements_unread_count"] == 0
    assert standing.calls_for(left, now) == []
    # What was left under another standing order is read anew, ten minutes after the
    # last turn: what could not run then may run now.
    with site.sessions.begin() as db:
        for incident in db.scalars(
            select(SupervisorIncident).where(SupervisorIncident.kind == standing.KIND)
        ):
            incident.facts = {**incident.facts, "order": "an earlier one"}
    with site.sessions() as db:
        anew = standing.survey(db, db.get_one(ProjectRecord, project_id), now)
    assert anew["enhancements_unread_count"] == 30
    site.operations.watch(now + timedelta(minutes=96))
    assert len(_standing(site)) == 4
    with site.sessions.begin() as db:
        for incident in db.scalars(
            select(SupervisorIncident).where(SupervisorIncident.kind == standing.KIND)
        ):
            if incident.facts.get("order") == standing.ORDER:
                db.delete(incident)
    assert "merged when its checks are green like every other" in standing.INSTRUCTIONS
    # A day after, they are put before it again.
    site.operations.watch(now + timedelta(hours=25))
    assert sorted(incident.facts["unread"] for incident in _standing(site)) == [6, 18, 30, 30]


def test_a_paused_queue_with_nothing_to_go_on_with_holds_no_other_work_back(site: Any) -> None:  # noqa: F811
    with site.sessions.begin() as db:
        item = db.get_one(BacklogItem, site.item_id)
        item.issue_labels, item.issue_state = ["enhancement"], "open"
    now = datetime.now(UTC)
    with site.sessions() as db:
        read = standing.survey(db, db.get_one(ProjectRecord, _project(site)), now)
    stands = {
        "queue": "q",
        "name": "Enhancements, 13 December (4)",
        "kind": "enhancements",
        "state": "paused",
        "made_by": "supervisor",
        "waiting": 0,
        "running": 0,
        "failed": 2,
        "paused_because": "2 items in a row failed.",
    }
    assert standing.calls_for({**read, "queues": [stands]}, now) == ["1 enhancement(s) are ready"]
    assert standing.calls_for({**read, "queues": [{**stands, "waiting": 1}]}, now) == [
        "1 queue(s) stand"
    ]


def test_a_draft_the_administrator_said_they_start_waits_for_them(site: Any) -> None:  # noqa: F811
    # 16 December: a draft the supervisor made on the administrator's word "starting is
    # mine" was started by its own turn eleven minutes later.
    now = datetime.now(UTC)
    with site.sessions() as db:
        read = standing.survey(db, db.get_one(ProjectRecord, _project(site)), now)
    draft = {
        "queue": "q",
        "name": "Unblock migration delivery",
        "kind": "enhancements",
        "state": "draft",
        "made_by": "supervisor",
        "waiting": 5,
        "running": 0,
        "failed": 0,
    }
    assert "1 queue(s) stand" in standing.calls_for({**read, "queues": [draft]}, now)
    held = {**draft, "administrator_starts": True}
    assert "1 queue(s) stand" not in standing.calls_for({**read, "queues": [held]}, now)
    assert '"administrator_starts"' in standing.INSTRUCTIONS


def test_by_rule_a_closed_issue_is_kept_where_its_labels_or_its_type_say(site: Any) -> None:  # noqa: F811
    from engineering_control.dashboard.backlog_items import (
        KEPT_AS_CLOSED_BUG,
        KEPT_AS_CLOSED_ISSUE,
    )

    project_id = _project(site)

    def closed(number: int, title: str, labels: list[str], **more: Any) -> BacklogItem:
        return BacklogItem(
            project_id=project_id,
            title=title,
            source="github",
            state="done",
            issue_number=number,
            issue_state="closed",
            issue_labels=labels,
            **more,
        )

    with site.sessions.begin() as db:
        db.add_all(
            [
                closed(301, "Sign-in fails after an hour", ["bug", "P1"]),
                closed(302, "bug: the export drops a row", []),
                closed(303, "Change request: one file for the workers", ["openspec"]),
                closed(304, "Add an export to CSV", ["enhancement"]),
                closed(305, "Something both", ["bug", "enhancement"]),
                closed(306, "Chosen by hand", [], routed_by="administrator"),
                BacklogItem(
                    project_id=project_id,
                    title="Still open, nobody typed it",
                    source="github",
                    state="accepted",
                    issue_number=307,
                    issue_state="open",
                    issue_labels=[],
                ),
            ]
        )
    _let(site, work_unasked=True)
    assert by_rule.Rules(site.sessions).keep(force=True) == 1
    with site.sessions() as db:
        keys = {
            section.id: section.key
            for section in db.scalars(
                select(ProjectSection).where(ProjectSection.project_id == project_id)
            )
        }
        kept = {
            item.issue_number: (keys.get(item.section_id), item.routed_by, item.routing_reason)
            for item in db.scalars(
                select(BacklogItem).where(BacklogItem.issue_number.between(301, 307))
            )
        }
        incident = db.scalars(
            select(SupervisorIncident).where(SupervisorIncident.kind == by_rule.KIND)
        ).one()
    assert kept[301] == ("bugs", "platform", "Label bug")
    assert kept[302] == ("bugs", "platform", KEPT_AS_CLOSED_BUG)
    assert kept[303] == ("issues", "platform", KEPT_AS_CLOSED_ISSUE)
    assert kept[304] == ("enhancement", "platform", "Label enhancement")
    # Labels of two sections decide nothing; the platform reads such an issue as an
    # enhancement everywhere else, and so it does here.
    assert kept[305] == ("issues", "platform", KEPT_AS_CLOSED_ISSUE)
    # What the administrator left in no section, and what is open, no rule sorts.
    assert kept[306][0] is None and kept[307][0] is None
    assert incident.facts["sorted"] == 5
    assert "5 closed issues given the section" in incident.summary


# --- closing what is done on GitHub --------------------------------------------------------


class _Pull:
    def __init__(self, state: str) -> None:
        self.state = state


class _Closing:
    """GitHub, as far as closing an issue goes: how a pull request stands, and what an
    issue was told as it was closed."""

    def __init__(self, pulls: dict[int, str]) -> None:
        self.pulls = pulls
        self.told: list[tuple[str, int, str, str, str | None]] = []
        self.reasons: list[str] = []

    async def pull_state(self, repository: str, number: int, *, reviews: bool = True) -> _Pull:
        assert reviews is False
        return _Pull(self.pulls[number])

    async def tell_issue(
        self,
        repository: str,
        number: int,
        body: str,
        marker: str,
        *,
        state: str | None = None,
        reason: str = "completed",
    ) -> dict[str, Any]:
        self.told.append((repository, number, body, marker, state))
        self.reasons.append(reason)
        return {"written": True, "before": "open"}


def _an_open_issue(site: Any, **facts: Any) -> UUID:  # noqa: F811
    with site.sessions.begin() as db:
        item = db.get_one(BacklogItem, site.item_id)
        item.issue_state, item.state, item.facts = "open", "accepted", facts or None
        return item.id


@pytest.mark.asyncio
async def test_the_supervisor_closes_an_issue_that_is_done_once_github_says_it_is_merged(
    site: Any,  # noqa: F811
) -> None:
    """Asked on 10 December: the supervisor is to close issues on GitHub itself, so that
    none stays open after the pull request that fixed it was merged."""
    issue = _an_open_issue(site)
    turn, token = await site.running_turn("Close what is done.")
    close = {"project": PROJECT, "item": str(issue), "reason": "Fixed with the lockfile of #97."}
    said, error = site.call(turn, token, "close_issue", **close, pull_request=97, confidence="high")
    assert not error and "Not done" in said and "closes an issue on GitHub" in said

    _let(site, close_unasked=True)
    # Without the pull request it is the supervisor's word alone: that waits.
    said, _ = site.call(turn, token, "close_issue", **close, confidence="high")
    assert "Not done" in said and "closes an issue on GitHub" in said
    said, _ = site.call(turn, token, "close_issue", **close, pull_request=97, confidence="medium")
    assert "Not done" in said and "not sure (confidence: medium)" in said
    said, error = site.call(turn, token, "close_issue", **close, pull_request=97, confidence="high")
    assert not error and said.startswith("Done: Close issue #11")
    (applied,) = [a for a in site.actions(outcome="applied") if a.tool == "close_issue"]
    assert applied.result["close"] == "waits" and applied.result["pull_request"] == 97

    # The pull request it named is not merged: nothing is closed, and the record says so.
    github = _Closing({97: "open", 98: "merged"})
    assert await site.toolbox.close_asked(github) == 0  # type: ignore[arg-type]
    assert github.told == []
    (refused,) = [a for a in site.actions(outcome="applied") if a.tool == "close_issue"]
    assert refused.result["close"] == "refused" and "not merged" in (refused.detail or "")
    with site.sessions() as db:
        assert db.get_one(BacklogItem, issue).issue_state == "open"

    # Named with the one that is merged, the issue is told why, closed, and the item follows.
    said, error = site.call(turn, token, "close_issue", **close, pull_request=98, confidence="high")
    assert not error and said.startswith("Done: Close issue #11")
    assert await site.toolbox.close_asked(github) == 1  # type: ignore[arg-type]
    ((_repository, number, body, marker, state),) = github.told
    assert number == 11 and state == "closed" and "engineering-control:closed:" in marker
    assert "supervisor" in body and "Pull request #98 is merged" in body
    assert "Fixed with the lockfile of #97." in body and "Open it again" in body
    with site.sessions() as db:
        item = db.get_one(BacklogItem, issue)
        assert (item.issue_state, item.state) == ("closed", "done")
        assert (item.facts or {})["github_state_reason"] == "completed"
    # Once: nothing is left to close, and an issue that is closed is not closed again.
    assert await site.toolbox.close_asked(github) == 0  # type: ignore[arg-type]
    said, error = site.call(turn, token, "close_issue", **close, pull_request=98, confidence="high")
    assert error and "closed already" in said
    # With no GitHub App at hand nothing is closed, and nothing fails.
    assert await site.toolbox.close_asked() == 0


@pytest.mark.asyncio
async def test_what_waits_for_github_is_done_also_after_more_than_two_hundred_before_it(
    site: Any,  # noqa: F811
) -> None:
    """Found on 2 January 2027: after 200 closings in seven days none was carried out any
    more, because only the oldest 200 were looked at, done or not."""
    _an_open_issue(site)
    at = datetime.now(UTC) - timedelta(hours=1)

    def record(tool: str, number: int, said: dict[str, Any]) -> SupervisorAction:
        said = {"repository": "gntik-ai/falcone-workflow", "number": number, **said}
        when = at + timedelta(seconds=number)
        return SupervisorAction(
            tool=tool, kind="operate", outcome="accepted", result=said, created_at=when
        )

    with site.sessions.begin() as db:
        for number in range(1000, 1201):
            db.add(record("close_issue", number, {"close": "closed"}))
            db.add(record("rate_bug", number, {"label": "set", "severity": "low"}))
        db.add(record("close_issue", 1300, {"close": "waits", "how": "overtaken", "why": "Old."}))
        db.add(record("rate_bug", 1301, {"label": "waits", "severity": "high"}))
    github = _Closing({})
    assert await site.toolbox.close_asked(github) == 1  # type: ignore[arg-type]
    assert [told[1] for told in github.told] == [1300]
    assert await site.toolbox.close_asked(github) == 0  # type: ignore[arg-type]
    assert [(number, said) for _, _, number, said in site.toolbox._rated()] == [(1301, "high")]


@pytest.mark.asyncio
async def test_what_was_overtaken_or_is_a_duplicate_is_closed_as_not_planned_when_it_is_let(
    site: Any,  # noqa: F811
) -> None:
    """Asked on 2 January 2027: the supervisors are to check their old issues and close
    the ones that can be closed, also those that are no longer wanted."""
    first = _an_open_issue(site)
    with site.sessions.begin() as db:
        one = db.get_one(BacklogItem, first)
        twin = BacklogItem(
            project_id=one.project_id,
            title="Asks for the same, later",
            source="github",
            state="accepted",
            repository=one.repository,
            issue_number=12,
            issue_state="open",
            issue_labels=[],
        )
        gone = BacklogItem(
            project_id=one.project_id,
            title="Closed long ago",
            source="github",
            state="done",
            repository=one.repository,
            issue_number=13,
            issue_state="closed",
            issue_labels=[],
        )
        db.add_all([twin, gone])
        db.flush()
        second = twin.id
    turn, token = await site.running_turn("Clean up the old issues.")
    double = {"project": PROJECT, "item": str(second), "reason": "All of it is in #11."}
    double |= {"how": "duplicate", "same_as": 11}
    old = {"project": PROJECT, "item": str(first), "reason": "The old engine was removed."}
    old |= {"how": "overtaken"}

    # That what is finished may be closed does not say that what is not done may be.
    _let(site, close_unasked=True)
    for asked in (double, old):
        said, error = site.call(turn, token, "close_issue", **asked, confidence="high")
        assert not error and "Not done" in said and "will not be done" in said

    _let(site, set_aside_unasked=True)
    said, _ = site.call(turn, token, "close_issue", **double, confidence="medium")
    assert "Not done" in said and "not sure (confidence: medium)" in said
    # The one it stands for is another one, and open; a pull request proves something else.
    for wrong, why in (
        ({"same_as": 12}, "Name the other open issue"),
        ({"same_as": 13}, "#13 is not open"),
        ({"same_as": 99}, "#99 is not open"),
        ({"same_as": None}, "Name the other open issue"),
        ({"how": "overtaken"}, "only for a duplicate"),
        ({"how": "done"}, "only for a duplicate"),
        ({"how": "unwanted"}, "done, overtaken or duplicate"),
        ({"pull_request": 97}, "proves that an issue is done"),
    ):
        said, error = site.call(
            turn, token, "close_issue", **{**double, **wrong}, confidence="high"
        )
        assert error and why in said, (wrong, said)

    said, error = site.call(turn, token, "close_issue", **double, confidence="high")
    assert not error and said.startswith("Done: Close issue #12") and "not planned" in said
    said, error = site.call(turn, token, "close_issue", **old, confidence="high")
    assert not error and "not planned: overtaken" in said
    github = _Closing({})
    assert await site.toolbox.close_asked(github) == 2  # type: ignore[arg-type]
    told = {number: body for _repository, number, body, _marker, _state in github.told}
    assert "Issue #11 asks for the same and stays open." in told[12]
    assert "overtaken" in told[11] and "The old engine was removed." in told[11]
    assert github.reasons == ["not_planned", "not_planned"]
    with site.sessions() as db:
        for key in (first, second):
            item = db.get_one(BacklogItem, key)
            assert item.issue_state == "closed"
            assert (item.facts or {})["github_state_reason"] == "not_planned"


@pytest.mark.asyncio
async def test_by_rule_an_issue_whose_pull_request_is_merged_is_closed_on_github(
    site: Any,  # noqa: F811
) -> None:
    project_id = _project(site)
    _an_open_issue(site, pull_request={"number": 97, "merged": True})

    def issue(number: int, **facts: Any) -> BacklogItem:
        return BacklogItem(
            project_id=project_id,
            title=f"Issue {number}",
            source="github",
            state="accepted",
            repository="gntik-ai/falcone-workflow",
            issue_number=number,
            issue_state="open",
            issue_labels=[],
            facts=facts,
        )

    with site.sessions.begin() as db:
        db.add_all(
            [
                # Not merged yet; opened again after it had been closed; staging still
                # shows the bug after that fix: none of them is closed by rule.
                issue(401, pull_request={"number": 90, "merged": False}),
                issue(402, pull_request={"number": 91, "merged": True}, reopened=1),
                issue(
                    403,
                    pull_request={"number": 92, "merged": True},
                    staging_check={"outcome": "shows", "pull": 92},
                ),
            ]
        )
    rules = by_rule.Rules(site.sessions)
    # Off: nothing is recorded.
    assert rules.keep(force=True) == 0
    _let(site, close_unasked=True)
    assert rules.keep(force=True) == 1
    (asked,) = [a for a in site.actions(outcome="applied") if a.tool == "close_issue"]
    assert (asked.result["by"], asked.run_id) == ("rule", None)
    assert asked.result["number"] == 11 and asked.result["pull_request"] == 97
    with site.sessions() as db:
        (incident,) = db.scalars(
            select(SupervisorIncident).where(SupervisorIncident.kind == by_rule.KIND)
        ).all()
        assert "1 issue whose pull request is merged closed on GitHub (#11)" in incident.summary
    # Asked once for an issue, whatever came of it.
    assert rules.keep(force=True) == 0

    github = _Closing({97: "merged"})
    assert await site.toolbox.close_asked(github) == 1  # type: ignore[arg-type]
    ((_repository, number, body, _marker, state),) = github.told
    assert number == 11 and state == "closed"
    assert body.startswith("Closed by Engineering Control, by rule. Pull request #97 is merged")
    with site.sessions() as db:
        assert db.get_one(BacklogItem, site.item_id).issue_state == "closed"
    assert any(
        "closed on GitHub" in line
        for line in by_rule.digest_lines(site.sessions, datetime.now(UTC) - timedelta(hours=1))
    )


@pytest.mark.asyncio
async def test_an_epic_that_came_in_as_an_issue_is_no_work_to_sort(site: Any) -> None:  # noqa: F811
    """Seen on 10 December in falcone-workflow: the supervisor filed the plan's Epics,
    which that project keeps as issues, under Issues."""
    project_id = _project(site)
    with site.sessions.begin() as db:
        issues = db.scalars(
            select(ProjectSection).where(
                ProjectSection.project_id == project_id, ProjectSection.key == "issues"
            )
        ).one()
        epic = BacklogItem(
            project_id=project_id,
            title="[falcone-workflow][EP-CON] Contracts and developer experience",
            source="github",
            state="accepted",
            issue_number=501,
            issue_state="open",
            issue_labels=["type:epic", "enhancement"],
        )
        story = BacklogItem(
            project_id=project_id,
            title="Story: a developer validates a workflow locally",
            source="github",
            state="accepted",
            issue_number=502,
            issue_state="open",
            issue_labels=[],
            section_id=issues.id,
            routed_by="supervisor",
            routing_reason="Plan work with a clear end.",
        )
        task = BacklogItem(
            project_id=project_id,
            title="Change request: validate a workflow file offline",
            source="github",
            state="accepted",
            issue_number=503,
            issue_state="open",
            issue_labels=[],
        )
        db.add_all([epic, story, task])
        db.flush()
        epic_id, story_id = epic.id, story.id
    with site.sessions() as db:
        read = standing.survey(db, db.get_one(ProjectRecord, project_id), datetime.now(UTC))
    assert [entry["issue"] for entry in read["unrouted"]] == [503]

    turn, token = await site.running_turn("Sort the backlog.")
    said, error = site.call(
        turn,
        token,
        "route_item",
        item=str(epic_id),
        section="issues",
        reason="An epic of the plan.",
        confidence="high",
    )
    assert error and "an Epic or a User Story" in said

    _let(site, work_unasked=True)
    assert by_rule.Rules(site.sessions).keep(force=True) == 1
    with site.sessions() as db:
        # The Epic is not routed as an enhancement, and the Story leaves its section.
        assert db.get_one(BacklogItem, epic_id).section_id is None
        moved = db.get_one(BacklogItem, story_id)
        assert (moved.section_id, moved.routed_by) == (None, "platform")
        assert moved.routing_reason == by_rule.PLAN_RECORD


def test_by_rule_what_a_flows_own_review_let_through_is_accepted(site: Any) -> None:  # noqa: F811
    from uuid import uuid4

    project_id = _project(site)

    def proposed(title: str, **more: Any) -> BacklogItem:
        return BacklogItem(
            project_id=project_id, title=title, source="manual", state="proposed", **more
        )

    with site.sessions.begin() as db:
        db.add_all(
            [
                proposed("Show the totals", proposed_by="discovery", source_run_id=uuid4()),
                proposed("A token is logged", proposed_by="audit", source_run_id=uuid4()),
                # The supervisor's own proposal and the administrator's draft still wait.
                proposed("An idea of the supervisor", proposed_by="supervisor"),
                proposed("A draft"),
            ]
        )
    _let(site, accept_unasked=True)
    by_rule.Rules(site.sessions).keep(force=True)
    with site.sessions() as db:
        states = dict(
            db.execute(
                select(BacklogItem.title, BacklogItem.state).where(BacklogItem.source == "manual")
            ).all()
        )
    assert states["Show the totals"] == states["A token is logged"] == "accepted"
    assert states["An idea of the supervisor"] == states["A draft"] == "proposed"


@pytest.mark.asyncio
async def test_what_can_be_undone_holds_when_the_supervisor_is_fairly_sure(
    site: Any,  # noqa: F811
) -> None:
    """Asked on 10 December: the supervisor manages practically everything, and asks
    only in a few delicate cases."""
    with site.sessions.begin() as db:
        db.get_one(BacklogItem, site.item_id).issue_state = "open"
        before = db.get_one(BacklogItem, site.item_id).state
    turn, token = await site.running_turn("Go on with the queue.")
    skip = {"item": str(site.item_id), "reason": "It needs a decision on the driver first."}
    said, error = site.call(turn, token, "skip_item", **skip, confidence="medium")
    assert not error and "Not done" in said and "not sure (confidence: medium)" in said
    _let(site, work_unasked=True)
    said, error = site.call(turn, token, "skip_item", **skip, confidence="low")
    assert not error and "Not done" in said and "not sure (confidence: low)" in said
    said, error = site.call(turn, token, "skip_item", **skip, confidence="medium")
    assert not error and said.startswith("Done: Skip")
    # What it set aside itself it takes up again when the reason is gone, the same way.
    with site.sessions() as db:
        kept = db.get_one(BacklogItem, site.item_id)
        assert kept.state == "skipped" and (kept.facts or {})["skipped_from"] == before
    back = {"item": str(site.item_id), "reason": "The project works in a namespace now."}
    said, error = site.call(turn, token, "reopen_item", **back, confidence="low")
    assert not error and "Not done" in said and "not sure (confidence: low)" in said
    said, error = site.call(turn, token, "reopen_item", **back, confidence="medium")
    assert not error and said.startswith("Done: Take")
    with site.sessions() as db:
        kept = db.get_one(BacklogItem, site.item_id)
        assert kept.state == before and (kept.facts or {})["reopened_by"] == "supervisor"
    # An item that is not set aside is not taken up again, and one the administrator set
    # aside is theirs.
    said, error = site.call(turn, token, "reopen_item", **back, confidence="high")
    assert error and "not set aside" in said
    with site.sessions.begin() as db:
        theirs = db.get_one(BacklogItem, site.item_id)
        theirs.state, theirs.facts = "skipped", {}
    said, error = site.call(turn, token, "reopen_item", **back, confidence="high")
    assert not error and "Not done" in said and "The administrator set this item aside" in said
    # What stays the administrator's is written down for the supervisor.
    assert "What stays the administrator's" in definition.DEFAULT_PROMPT
    assert definition.current_prompt(definition._PROMPT_UNTIL_CLOSING) == definition.DEFAULT_PROMPT
    assert definition.TOOLS["close_issue"].default_mode == "confirm"


def test_a_bug_that_waits_only_for_its_severity_calls_for_a_turn(site: Any) -> None:  # noqa: F811
    """On live two bugs of falcone-workflow were published on 14 December with no severity.
    Its flow does not show a bug on staging first, so a fix starts only from a rated bug;
    the order told the supervisor to rate such bugs, and nothing gave it a turn for them:
    nothing of the project moved for hours."""
    bug = _a_bug(site, severity=None)
    with site.sessions.begin() as db:
        item = db.get_one(BacklogItem, bug)
        db.add(
            BacklogItem(
                project_id=item.project_id,
                section_id=item.section_id,
                title="The CI check is given the database it needs",
                source="github",
                state="accepted",
                issue_number=383,
                issue_state="open",
                issue_labels=[],
                proposed_by="supervisor",
            )
        )
    now = datetime.now(UTC)

    def read_now() -> dict[str, Any]:
        with site.sessions() as db:
            return standing.survey(db, db.get_one(ProjectRecord, _project(site)), now)

    read = read_now()
    if read["bugs_ready_count"]:
        pytest.skip("the flow of the test project shows a bug on staging first")
    assert read["bugs_to_rate_count"] == 1
    assert [entry["issue"] for entry in read["untyped_own"]] == [383]
    # Only where the project lets the supervisor rate and type bugs by itself.
    assert standing.calls_for(read, now) == []
    _let(site, work_unasked=True, bug_unasked=True)
    read = read_now()
    assert standing.calls_for(read, now) == [
        "1 bug(s) wait for a severity",
        "1 issue(s) it proposed have no type",
    ]
    marked = standing.signature(read)
    assert marked != standing.signature({**read, "bugs_to_rate_count": 0})
    assert marked != standing.signature({**read, "untyped_own_count": 0})
    site.operations.watch(now)
    (incident,) = _standing(site)
    assert incident.facts["reasons"][0] == "1 bug(s) wait for a severity"
    assert '"bugs_to_rate_count"' in standing.INSTRUCTIONS
    assert '"untyped_own"' in standing.INSTRUCTIONS

    # Once it has a severity, it is a bug whose fix can start, and no longer one to rate.
    with site.sessions.begin() as db:
        db.add(
            BugRecord(
                project_id=_project(site),
                item_id=bug,
                severity="medium",
                confirmed_at=datetime.now(UTC),
            )
        )
    read = read_now()
    assert read["bugs_to_rate_count"] == 0 and read["bugs_ready_count"] == 1


def test_queues_that_stand_still_through_the_turns_are_put_to_it_again_and_told(
    site: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 17 December: two queues of falcone stood paused overnight, each waiting for work no
    # queue held, while seven turns closed their incidents saying what they waited for.
    _let(site, work_unasked=True)
    stands = {
        "queue": "q",
        "name": "Migration foundation",
        "kind": "enhancements",
        "state": "paused",
        "made_by": "supervisor",
        "waiting": 3,
        "running": 0,
        "failed": 0,
        "paused_because": "It waits for #383.",
    }
    monkeypatch.setattr(standing, "_queues", lambda db, project: ([dict(stands)], set()))
    order = standing.Standing()
    start = datetime.now(UTC)

    def look(at: datetime, *, ends: str = "handled") -> list[SupervisorIncident]:
        order._looked.clear()
        with site.sessions.begin() as db:
            made = order.due(db, at)
            for incident in made:
                incident.created_at = at
                db.add(incident)
            db.flush()
            for incident in made:
                incident.state = ends
        return made

    (first,) = look(start)
    assert "1 queue(s) stand" in first.facts["reasons"]
    assert first.facts["queues"] == ["q:3:0"] and "stuck" not in first.facts
    # The same state is not asked again within the day, until it has stood three hours.
    assert look(start + timedelta(hours=1)) == []
    assert look(start + timedelta(hours=2, minutes=59)) == []
    (stuck,) = look(start + timedelta(hours=3, minutes=1))
    assert stuck.facts["stuck"] == start.isoformat()
    assert stuck.facts["queues_since"] == start.isoformat()
    assert any("stood still since" in reason for reason in stuck.facts["reasons"])
    # Told once for each time they stick.
    assert look(start + timedelta(hours=5)) == []
    # Something moved: a new state; standing three hours again is told again.
    stands["waiting"] = 2
    (moved,) = look(start + timedelta(hours=6))
    assert "stuck" not in moved.facts and moved.facts["queues"] == ["q:2:0"]
    (again,) = look(start + timedelta(hours=9, minutes=1))
    assert again.facts["stuck"] == (start + timedelta(hours=6)).isoformat()

    with site.sessions() as db:
        prompt = standing.asked(db, again)
        plain = standing.asked(db, moved)
    assert "what was done did not move them" in prompt
    assert "what was done did not move them" not in plain
    assert "never left standing" in standing.INSTRUCTIONS


def test_a_turn_given_before_queues_were_marked_counts_from_its_own_time(
    site: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime.now(UTC)
    with site.sessions() as db:
        read = standing.survey(db, db.get_one(ProjectRecord, _project(site)), now)
    paused = {"queue": "q", "state": "paused", "waiting": 1, "failed": 0}
    read = {**read, "queues": [paused]}
    earlier = SupervisorIncident(
        kind=standing.KIND,
        ref="x",
        state="handled",
        facts={"signature": standing.signature(read)},
        created_at=now - timedelta(hours=8),
    )
    assert standing.stuck_since(read, earlier, now) == now - timedelta(hours=8)
    earlier.facts = {"signature": "other"}
    assert standing.stuck_since(read, earlier, now) == now
    assert standing.stuck_since({**read, "queues": []}, earlier, now) is None
