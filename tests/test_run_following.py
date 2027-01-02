"""The supervisor follows every run: the feed of what happens to a run, the moments in
it, the run's record, a run paused at the end of its step, and notes for its next step."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select

from engineering_control.db.models import (
    RunAmendment,
    RunEvent,
    SandboxRun,
    SandboxStep,
    SupervisorIncident,
)
from engineering_control.engine import stages
from engineering_control.sandbox.runs import NOTES_WAITING, pause_of
from engineering_control.supervisor import following
from engineering_control.supervisor.definition import DEFAULT_PROMPT, default_tools
from tests.test_operations import _incidents, site  # noqa: F401 - ``site`` is a fixture
from tests.test_supervisor import world  # noqa: F401 - the fixture ``site`` rests on


def _follow(site: Any, follow: bool = True, enabled: bool = True) -> None:  # noqa: F811
    site.definitions.save(
        prompt=DEFAULT_PROMPT,
        skills=[],
        tools=default_tools(),
        providers=["claude", "chatgpt"],
        account_id=None,
        exclusive=False,
        models={},
        note=None,
        operations={"enabled": enabled, "per_hour": 6, "follow": follow},
    )


def _step(
    site: Any,  # noqa: F811
    run_id: str,
    name: str,
    outcome: str,
    *,
    state: str = "succeeded",
    detail: str | None = None,
    round_number: int | None = None,
    end: bool = True,
) -> UUID:
    """Carry a step of that name out the way the launcher does: the run's open step when
    it has that name, a new one otherwise."""
    with site.sessions() as session:
        step = session.scalar(
            select(SandboxStep).where(
                SandboxStep.run_id == UUID(run_id),
                SandboxStep.name == name,
                SandboxStep.state == "pending",
            )
        )
    if step is None:
        site.runs.add_step(
            UUID(run_id),
            name=name,
            provider=None,
            given={"round": round_number} if round_number else None,
        )
        with site.sessions() as session:
            step = session.scalar(
                select(SandboxStep)
                .where(SandboxStep.run_id == UUID(run_id))
                .order_by(SandboxStep.position.desc())
                .limit(1)
            )
    site.runs.step_started(step.id, None)
    if end:
        site.runs.step_finished(step.id, state=state, outcome=outcome, detail=detail)
    return step.id


def _events(site: Any, run_id: str) -> list[RunEvent]:  # noqa: F811
    with site.sessions() as session:
        return list(
            session.scalars(
                select(RunEvent)
                .where(RunEvent.run_id == UUID(run_id))
                .order_by(RunEvent.created_at, RunEvent.position)
            )
        )


def _moments(site: Any) -> list[SupervisorIncident]:  # noqa: F811
    return [incident for incident in _incidents(site) if incident.kind == following.KIND]


def _ended_well(site: Any, rounds: int = 1, seconds: int = 60) -> str:  # noqa: F811
    """A run of the item's flow that ended well, with a step ``implement`` of that length."""
    run = site.runs.start_item(site.item_id, toolchain={})
    step_id = _step(site, run["id"], "implement", "done", round_number=rounds)
    with site.sessions.begin() as session:
        step = session.get(SandboxStep, step_id)
        step.started_at = step.finished_at - timedelta(seconds=seconds)
    site.runs.run_finished(UUID(run["id"]), state="succeeded", outcome="done", detail=None)
    return str(run["id"])


# --- what is fixed ------------------------------------------------------------------------


def test_stages_and_expected_answers_are_read_from_the_task() -> None:
    assert stages.stage_of("staging.reproduce") == "A"
    assert stages.stage_of("agent.review") == "B" and stages.stage_of("fix.verdict") == "B"
    assert stages.stage_of("github.checks") == "C" and stages.stage_of("people.approval") == "C"
    assert stages.stage_of("deploy.argocd") == "D" and stages.stage_of("staging.recheck") == "D"
    # Cloning again to repair a red check is no new stage.
    assert stages.stage_of("workspace.clone") is None and stages.stage_of("control.when") is None
    assert stages.expected("staging.reproduce") == "shows"
    assert stages.expected("fix.verdict") == "sound"
    # An answer that only sends the run round its loop is a round, not the unexpected one.
    assert not stages.unexpected("agent.review", "changes")
    assert stages.round_used("agent.review", "changes")
    assert stages.unexpected("fix.verdict", "doubt")
    assert stages.unexpected("staging.reproduce", "does_not_show")
    assert stages.unexpected("check.tests", "regression")
    assert stages.unexpected("staging.recheck", "shows")
    # Which way a choice went is never unexpected, nor is the administrator's own answer.
    assert not stages.unexpected("model.choose", "search")
    assert not stages.unexpected("people.approval", "discard")
    assert not stages.unexpected("agent.review", "pass")


# --- the feed -----------------------------------------------------------------------------


def test_what_happens_to_a_run_is_written_as_it_happens(site: Any) -> None:  # noqa: F811
    run = site.runs.start_item(site.item_id, toolchain={})
    _step(site, run["id"], "prepare", "ok")
    _step(site, run["id"], "implement", "done", round_number=1)
    _step(site, run["id"], "review", "changes", detail="The test is missing.")
    site.runs.run_progress(UUID(run["id"]), outcome="published", detail="Pull request 7.")
    # Asked again at every pass: said once.
    site.runs.run_progress(UUID(run["id"]), outcome="published", detail="Pull request 7.")
    site.runs.run_waiting(UUID(run["id"]), outcome="checks_passed", detail="Merge it?")
    site.runs.decide(UUID(run["id"]), "publish")
    site.runs.run_finished(UUID(run["id"]), state="succeeded", outcome="merged", detail=None)
    events = _events(site, run["id"])
    assert sorted(event.kind for event in events) == sorted(
        ["began", "ended"] * 3 + ["progress", "waits", "decided", "finished"]
    )
    ended = {event.step: event for event in events if event.kind == "ended"}
    assert (ended["review"].outcome, ended["review"].detail) == ("changes", "The test is missing.")
    assert all(event.weighed_at is None and event.task is None for event in events)

    # The platform weighs them, with the task and the stage each belongs to. Nobody is
    # asked: the supervisor follows the runs only where that is switched on.
    site.operations.watch()
    events = _events(site, run["id"])
    assert all(event.weighed_at is not None for event in events)
    by_step = {event.step: event for event in events if event.kind == "ended"}
    assert (by_step["implement"].task, by_step["implement"].stage) == ("agent.implement", "B")
    assert by_step["prepare"].stage is None
    assert {e.stage for e in events if e.kind in ("progress", "waits", "finished")} == {"C"}
    assert _moments(site) == []

    # A turn of the supervisor is not work on a project: nothing of it is in the feed.
    with site.sessions() as session:
        kinds = set(
            session.scalars(
                select(SandboxRun.kind).where(SandboxRun.id.in_(select(RunEvent.run_id)))
            )
        )
    assert kinds == {"deliver_issue"}


def test_the_moments_of_a_run_are_incidents_when_the_supervisor_follows(
    site: Any,  # noqa: F811
) -> None:
    _follow(site)
    run = site.runs.start_item(site.item_id, toolchain={})
    _step(site, run["id"], "prepare", "ok")
    _step(site, run["id"], "implement", "done")
    # A round is used: counted, and no moment by itself.
    _step(site, run["id"], "review", "changes")
    # A step is recorded under a word of its own; what counts is the answer the flow goes
    # on by. A clone recorded as "cloned" answered "ok": no moment.
    told = _step(site, run["id"], "tests", "tests_failing", end=False)
    site.runs.note_step(told, {"went": "failed"})
    site.runs.step_finished(told, state="succeeded", outcome="tests_failing", detail="1 of 10.")
    cloned = _step(site, run["id"], "prepare", "cloned", end=False)
    site.runs.note_step(cloned, {"went": "ok"})
    site.runs.step_finished(cloned, state="succeeded", outcome="cloned", detail="Cloned.")
    site.operations.watch()
    assert _moments(site) == []
    # Not the expected answer.
    _step(site, run["id"], "verify", "regression", detail="A test that passed fails now.")
    site.operations.watch()
    (answer,) = _moments(site)
    assert answer.facts["moment"] == "answer" and answer.facts["step"] == "verify"
    assert answer.facts["expected"] == "passed" and answer.run_id == UUID(run["id"])
    assert "answered “regression” where “passed” is expected" in answer.summary

    # The end of a stage, and a task of the platform's own that did not go as hoped.
    site.runs.run_progress(UUID(run["id"]), outcome="published", detail="Pull request 7.")
    site.runs.run_progress(UUID(run["id"]), outcome="checks_failed", detail="The build is red.")
    site.runs.run_progress(UUID(run["id"]), outcome="deploying", detail="Argo CD is asked.")
    site.runs.run_finished(UUID(run["id"]), state="succeeded", outcome="verified", detail=None)
    site.operations.watch()
    # Seen again, nothing is opened twice.
    site.operations.watch()
    said = [
        (m.facts["moment"], m.facts.get("stage"), m.facts.get("outcome")) for m in _moments(site)
    ]
    assert said == [
        ("answer", None, "regression"),
        ("stage", "B", "published"),
        ("answer", None, "checks_failed"),
        ("stage", "C", "deploying"),
        ("stage", "D", "verified"),
    ]
    # A moment is no trouble: it is never put before the administrator instead.
    assert [entry for entry in site.operations.inbox() if entry["run_id"] == run["id"]] == []


@pytest.mark.asyncio
async def test_the_supervisor_is_told_where_a_run_stands_in_a_turn(site: Any) -> None:  # noqa: F811
    _follow(site)
    run = site.runs.start_item(site.item_id, toolchain={})
    _step(site, run["id"], "implement", "done")
    _step(site, run["id"], "verify", "regression", detail="A test that passed fails now.")
    site.operations.watch()
    turn_id = site.operations.dispatch()
    assert turn_id is not None
    (moment,) = _moments(site)
    assert (moment.state, moment.turn_run_id) == ("looking", turn_id)
    await site.launcher.tick()
    prompt = site.job()["commands"][0]["stdin"]
    assert following.INSTRUCTIONS.splitlines()[0] in prompt
    assert "The run's record:" in prompt and '"expected": "passed"' in prompt
    assert '"answer": "regression"' in prompt and f"run {run['id']}" in prompt


def test_trouble_goes_before_moments_and_a_moment_passes(site: Any) -> None:  # noqa: F811
    from tests.test_operations import _failed_run

    _follow(site)
    run = site.runs.start_item(site.item_id, toolchain={})
    _step(site, run["id"], "verify", "regression")
    site.runs.run_finished(UUID(run["id"]), state="cancelled", outcome="cancelled", detail=None)
    site.operations.watch()
    failed = _failed_run(site)
    site.operations.watch()
    turn_id = site.operations.dispatch()
    with site.sessions() as session:
        turn = session.get(SandboxRun, turn_id)
    looked = {incident.kind for incident in _incidents(site) if incident.state == "looking"}
    assert looked == {"run_failed"} and failed in turn.title or "failed" in turn.title

    # A moment nobody looked at while it mattered is closed, and says so.
    later = datetime.now(UTC) + following.PASSED_AFTER + timedelta(minutes=1)
    site.operations.watch(later)
    (moment,) = _moments(site)
    assert moment.state == "handled" and moment.diagnosis == following.PASSED


def test_more_rounds_and_a_longer_step_than_usual_are_moments(site: Any) -> None:  # noqa: F811
    _follow(site)
    # Too few runs to say what is usual: no rule speaks.
    for _ in range(following.USUAL_LEAST - 1):
        _ended_well(site, rounds=2)
    run = site.runs.start_item(site.item_id, toolchain={})
    _step(site, run["id"], "implement", "done", round_number=3)
    site.operations.watch()
    assert [m for m in _moments(site) if m.facts["moment"] == "rounds"] == []
    site.runs.run_finished(UUID(run["id"]), state="cancelled", outcome="cancelled", detail=None)

    _ended_well(site, rounds=2)
    run = site.runs.start_item(site.item_id, toolchain={})
    _step(site, run["id"], "implement", "done", round_number=2)
    site.operations.watch()
    assert [m for m in _moments(site) if m.facts["moment"] == "rounds"] == []
    step_id = _step(site, run["id"], "implement", "", round_number=3, end=False)
    site.operations.watch()
    (rounds,) = [m for m in _moments(site) if m.facts["moment"] == "rounds"]
    assert (rounds.facts["round"], rounds.facts["usual_most"]) == (3, 2)
    assert "began round 3" in rounds.summary and "used at most 2" in rounds.summary

    # The step has run far longer than a step of its name does in those runs.
    assert [m for m in _moments(site) if m.facts["moment"] == "slow"] == []
    with site.sessions.begin() as session:
        session.get(SandboxStep, step_id).started_at = datetime.now(UTC) - timedelta(minutes=40)
    site.operations.watch()
    (slow,) = [m for m in _moments(site) if m.facts["moment"] == "slow"]
    assert slow.facts["minutes"] >= 39 and slow.facts["usual_minutes"] == 1
    site.operations.watch()
    assert len([m for m in _moments(site) if m.facts["moment"] == "slow"]) == 1


# --- the run's record ---------------------------------------------------------------------


def test_a_runs_record_is_fixed_and_short(site: Any) -> None:  # noqa: F811
    run = site.runs.start_item(site.item_id, toolchain={})
    _step(site, run["id"], "prepare", "ok")
    _step(site, run["id"], "implement", "done", round_number=1)
    _step(site, run["id"], "review", "changes", detail="The test is missing.", round_number=1)
    _step(site, run["id"], "implement", "done", round_number=2)
    site.runs.run_progress(UUID(run["id"]), outcome="published", detail="Pull request 7.")
    site.runs.add_note(
        UUID(run["id"]),
        text="The reader asked for a test of the sign-out.",
        by="supervisor",
        why="Its last answer.",
    )
    site.operations.watch()
    record = site.operations.following.record(UUID(run["id"]))
    assert set(record) == {
        "run",
        "stages",
        "after_the_steps",
        "cost",
        "rounds",
        "queue",
        "notes",
        "amendments",
        "said_before",
        "actions",
        "line",
    }
    assert record["run"]["flow"] == "deliver-issue" and record["run"]["stands"] == "published"
    assert [group["stage"] for group in record["stages"]] == [None, "B"]
    review = next(s for s in record["stages"][1]["steps"] if s["step"] == "review")
    assert (review["answer"], review["expected"], review["said"]) == (
        "changes",
        "pass",
        "The test is missing.",
    )
    assert record["rounds"]["used"] == 2 and record["rounds"]["usual_most"] is None
    assert [h["stands"] for h in record["after_the_steps"]] == ["published"]
    assert record["notes"][0]["by"] == "supervisor" and record["notes"][0]["told_to"] is None
    assert record["line"]["out"] == 0


# --- paused at the end of its step ---------------------------------------------------------


@pytest.mark.asyncio
async def test_a_paused_run_begins_nothing_until_it_is_let_go_on(site: Any) -> None:  # noqa: F811
    run = site.runs.start_item(site.item_id, toolchain={})
    run_id = UUID(run["id"])
    with pytest.raises(Exception, match="Say why"):
        site.runs.pause(run_id, why="no", by="supervisor")
    paused = site.runs.pause(run_id, why="The reader and the maker disagree.", by="supervisor")
    assert pause_of(paused["data"])["by"] == "supervisor"
    with pytest.raises(Exception, match="paused already"):
        site.runs.pause(run_id, why="Once more, with a reason.", by="administrator")
    await site.launcher.tick()
    await site.launcher.tick()
    held = site.runs.get(run_id)
    assert held["state"] in ("queued", "running")
    (first,) = held["steps"]
    assert first["state"] == "pending"
    assert first["detail"] == "Paused by the supervisor: The reader and the maker disagree."
    assert site.fake.pods == {}
    # It waits for whoever lets it go on: said in the inbox, and no trouble.
    (entry,) = [e for e in site.runs.inbox() if e["kind"] == "run_paused"]
    assert entry["run_id"] == run["id"] and "The reader and the maker disagree." in entry["detail"]
    with site.sessions.begin() as session:
        for step in session.scalars(select(SandboxStep).where(SandboxStep.run_id == run_id)):
            step.created_at = datetime.now(UTC) - timedelta(hours=2)
    site.operations.watch()
    assert [i for i in _incidents(site) if i.kind == "run_stalled"] == []

    site.runs.resume(run_id, by="administrator")
    with pytest.raises(Exception, match="not paused"):
        site.runs.resume(run_id, by="administrator")
    await site.launcher.tick()
    # It is tried again: here it finds no way to check the repository out, and says so.
    assert "nothing can be checked out" in site.runs.get(run_id)["steps"][0]["detail"]
    assert [e.kind for e in _events(site, run["id"]) if e.kind in ("paused", "went_on")] == [
        "paused",
        "went_on",
    ]
    # A run that has ended has nothing to pause, and is not shown as held.
    site.runs.pause(run_id, why="Held once more, and then it ends.", by="administrator")
    assert site.operations.following.record(run_id)["run"]["paused"] is not None
    site.runs.run_finished(run_id, state="cancelled", outcome="cancelled", detail=None)
    assert site.operations.following.record(run_id)["run"]["paused"] is None
    with pytest.raises(Exception, match="nothing to pause"):
        site.runs.pause(run_id, why="Too late for that.", by="administrator")


# --- notes for the steps to come ------------------------------------------------------------


def test_a_note_is_told_once_to_the_step_it_waits_for(site: Any) -> None:  # noqa: F811
    from engineering_control.engine.tasks import Context

    run = site.runs.start_item(site.item_id, toolchain={})
    run_id = UUID(run["id"])
    prepare = _step(site, run["id"], "prepare", "ok")
    general = site.runs.add_note(
        run_id, text="The repository's tests need Node 22.", by="administrator"
    )
    for_review = site.runs.add_note(
        run_id, text="Look at the sign-out path first.", by="supervisor", why="Seen.", step="review"
    )
    assert general["about"] == 1 and for_review["step"] == "review"
    site.runs.add_step(run_id, name="implement", provider="claude", given={"round": 1})
    with site.sessions() as session:
        implement = session.scalar(
            select(SandboxStep).where(SandboxStep.run_id == run_id, SandboxStep.name == "implement")
        )
    # The step that begins next is told the note that names no step; the one for the
    # reader waits for the reader.
    waiting = site.runs.notes_for(implement.id)
    assert [note["id"] for note in waiting] == [general["id"]]
    ctx = Context.__new__(Context)
    ctx.notes, ctx.notes_told, ctx.agent = waiting, [], None
    told = ctx.as_agent("Implement the item.")
    assert told.startswith("Implement the item.\n\n## Notes for this step\n")
    assert "no note says how you are to decide" in told
    assert told.rstrip().endswith("- The repository's tests need Node 22.")
    site.runs.notes_told(implement.id, ctx.notes_told)
    # Told: it stays with that step, also when the step is tried again, and is not
    # taken back any more.
    assert [note["id"] for note in site.runs.notes_for(implement.id)] == [general["id"]]
    assert site.runs.notes_for(prepare) == []
    with pytest.raises(Exception, match="was told this note already"):
        site.runs.take_back_note(run_id, UUID(general["id"]))
    site.runs.take_back_note(run_id, UUID(for_review["id"]))
    listed = {note["id"]: note for note in site.runs.notes(run_id)}
    assert listed[general["id"]]["used_position"] == implement.position
    assert listed[for_review["id"]]["taken_back_at"] is not None

    # Work that goes on in a next part is the same work: it keeps the note. The reader, and
    # a later round of the same step, do not.
    def begun(name: str, before: UUID, outcome: str) -> Any:
        with site.sessions.begin() as session:
            session.get(SandboxStep, before).outcome = outcome
        site.runs.add_step(run_id, name=name, provider="claude", given={"round": 1})
        with site.sessions() as session:
            return session.scalar(
                select(SandboxStep)
                .where(SandboxStep.run_id == run_id)
                .order_by(SandboxStep.position.desc())
                .limit(1)
            )

    second = begun("implement", implement.id, "unfinished")
    third = begun("implement", second.id, "unfinished")
    assert [note["id"] for note in site.runs.notes_for(second.id)] == [general["id"]]
    assert [note["id"] for note in site.runs.notes_for(third.id)] == [general["id"]]
    review = begun("review", third.id, "implemented")
    assert site.runs.notes_for(review.id) == []
    assert site.runs.notes_for(begun("implement", review.id, "changes_requested").id) == []

    # A few notes wait at most, and a run that has ended takes none.
    for index in range(NOTES_WAITING):
        site.runs.add_note(run_id, text=f"Note number {index} for the run.", by="administrator")
    with pytest.raises(Exception, match="notes wait for the run's steps already"):
        site.runs.add_note(run_id, text="One note too many.", by="administrator")
    site.runs.run_finished(run_id, state="cancelled", outcome="cancelled", detail=None)
    with pytest.raises(Exception, match="has ended"):
        site.runs.add_note(run_id, text="For a step that never comes.", by="administrator")
    with site.sessions() as session:
        assert session.scalar(select(RunAmendment.kind).limit(1)) == "note"


# --- the supervisor's tools ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_supervisor_adds_a_note_and_pauses_a_run_with_a_reason(site: Any) -> None:  # noqa: F811
    run = site.runs.start_item(site.item_id, toolchain={})
    run_id = UUID(run["id"])
    turn, token = await site.running_turn("How is the run going?")
    said, error = site.call(turn, token, "get_run_record", run=run["id"])
    assert not error and '"flow":"deliver-issue"' in said

    said, error = site.call(
        turn,
        token,
        "add_run_note",
        run=run["id"],
        note="The item names the sign-out path: start there.",
        reason="The report says where it fails.",
    )
    assert not error and said.startswith("Done: Add a note for the next step of the run")
    (note,) = site.runs.notes(run_id)
    assert (note["by"], note["why"]) == ("supervisor", "The report says where it fails.")
    said, error = site.call(
        turn, token, "take_back_run_note", run=run["id"], note=note["id"], reason="Not needed."
    )
    assert not error and site.runs.notes(run_id)[0]["taken_back_at"] is not None

    said, error = site.call(turn, token, "pause_run", run=run["id"])
    assert error and "a reason is required" in said
    said, error = site.call(
        turn, token, "pause_run", run=run["id"], reason="The reader and the maker disagree."
    )
    assert not error and said.startswith("Done: Pause the run")
    assert pause_of(site.runs.get(run_id)["data"])["by"] == "supervisor"
    # It lets go what it paused itself; what the administrator paused waits for them.
    said, error = site.call(turn, token, "resume_run", run=run["id"], reason="They agree now.")
    assert not error and pause_of(site.runs.get(run_id)["data"]) is None
    site.runs.pause(run_id, why="I want to read it first.", by="administrator")
    said, error = site.call(turn, token, "resume_run", run=run["id"], reason="It looks fine.")
    assert "Not done" in said and "The administrator paused this run." in said
    assert pause_of(site.runs.get(run_id)["data"])["by"] == "administrator"
    # Its own turn is not work on a project.
    said, error = site.call(turn, token, "pause_run", run=str(turn), reason="Me, for a while.")
    assert error and "Only a run of work" in said
    # What it did about the run is in the run's record.
    record = site.operations.following.record(run_id)
    assert [action["tool"] for action in record["actions"]] == [
        "add_run_note",
        "take_back_run_note",
        "pause_run",
        "resume_run",
        "resume_run",
    ]
    assert record["actions"][-1]["outcome"] == "pending"


# --- the console ----------------------------------------------------------------------------


def test_the_console_shows_and_steers_what_follows_a_run(site: Any) -> None:  # noqa: F811
    from fastapi.testclient import TestClient

    from engineering_control.config import Settings
    from engineering_control.dashboard.app import create_app
    from engineering_control.dashboard.repository import DashboardRepository

    run = site.runs.start_item(site.item_id, toolchain={})
    _step(site, run["id"], "prepare", "ok")
    _step(site, run["id"], "implement", "done", end=False)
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

        shown = client.get(f"/api/dashboard/runs/{run['id']}").json()["followed"]
        assert shown["paused"] is None and shown["notes"] == [] and shown["stages"]["2"] == "B"
        assert post(f"/runs/{run['id']}/pause", why="no").status_code == 422
        paused = post(f"/runs/{run['id']}/pause", why="I want to read the change first.")
        assert paused.status_code == 200
        noted = post(f"/runs/{run['id']}/notes", text="Keep the public interface as it is.")
        assert noted.status_code == 201 and noted.json()["by"] == "administrator"
        shown = client.get(f"/api/dashboard/runs/{run['id']}").json()["followed"]
        assert shown["paused"]["by"] == "administrator"
        assert [note["text"] for note in shown["notes"]] == ["Keep the public interface as it is."]
        inbox = client.get("/api/dashboard/inbox").json()
        entries = inbox.get("items") or inbox.get("entries") or inbox
        assert any(entry.get("kind") == "run_paused" for entry in entries)
        taken = post(f"/runs/{run['id']}/notes/{noted.json()['id']}/take-back")
        assert taken.status_code == 200 and taken.json()["taken_back_at"] is not None
        assert post(f"/runs/{run['id']}/resume").status_code == 200
        assert post(f"/runs/{run['id']}/resume").status_code == 409
        shown = client.get(f"/api/dashboard/runs/{run['id']}").json()["followed"]
        assert shown["paused"] is None and shown["notes"][0]["taken_back"] is True

        # The switch is the administrator's, and off until they turn it on.
        settings = client.get("/api/dashboard/supervisor/settings").json()
        definition = settings["definition"]
        assert definition["operations"]["follow"] is False
        saved = post(
            "/supervisor/settings",
            current_password=password,
            prompt=definition["prompt"],
            skills=definition["skills"],
            tools=definition["tools"],
            providers=definition["providers"],
            operations={"enabled": True, "per_hour": 4, "follow": True},
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["operations"] == {
            "enabled": True,
            "per_hour": 4,
            "follow": True,
            "api_fallback": False,
        }
        assert {"get_run_record", "add_run_note", "pause_run", "resume_run"} <= {
            tool["name"] for tool in settings["catalogue"]
        }


def test_standing_work_takes_turns_with_run_moments_and_a_paused_project_comes_first(
    site: Any,  # noqa: F811
) -> None:
    """On live a queue of followed runs left a moment at every step, every turn went to
    them, and the work of four projects stood for two hours behind it."""
    from engineering_control.db.models import SandboxRun
    from engineering_control.supervisor import standing

    _follow(site)
    now = datetime.now(UTC)
    run = site.runs.start_item(site.item_id, toolchain={})
    with site.sessions.begin() as session:

        def waits(kind: str, minutes: int, **given: Any) -> None:
            session.add(
                SupervisorIncident(
                    kind=kind,
                    ref=f"{kind}:{minutes}",
                    state="open",
                    summary=f"{kind} of {minutes} minutes ago",
                    created_at=now - timedelta(minutes=minutes),
                    **given,
                )
            )

        waits(following.KIND, 50, run_id=UUID(run["id"]), facts={"moment": "stage"})
        waits(standing.KIND, 40, facts={"project": "falcone", "reasons": ["3 queue(s) stand"]})
        waits(standing.KIND, 5, facts={"project": "falcone", "reasons": [standing.PAUSED]})
        waits(following.KIND, 4, run_id=UUID(run["id"]), facts={"moment": "stage"})

    def given() -> str:
        turn = site.operations.dispatch(now)
        assert turn is not None
        with site.sessions.begin() as session:
            session.get(SandboxRun, turn).state = "succeeded"
            looked = session.scalars(
                select(SupervisorIncident).where(SupervisorIncident.turn_run_id == turn)
            ).all()
            for incident in looked:
                incident.state = "handled"
            return ", ".join(sorted({incident.summary for incident in looked}))

    # The paused project first, then the run's moments, then the work that waited longest.
    assert given() == f"{standing.KIND} of 5 minutes ago"
    assert given() == f"{following.KIND} of 4 minutes ago, {following.KIND} of 50 minutes ago"
    assert given() == f"{standing.KIND} of 40 minutes ago"
    assert site.operations.dispatch(now) is None
