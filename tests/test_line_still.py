"""A lane of calls that stands still is said: on the Calls page, in what waits for the
administrator, and by the chat channel, once for each time it does."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from engineering_control.db.models import ModelCall, ProviderAccount, SandboxRun, SandboxStep
from engineering_control.models import calls
from tests.test_sandbox_delivery import world  # noqa: F401 - ``world`` is a fixture

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def account(sessions: Any, name: str = "claude one", **more: Any) -> UUID:
    with sessions.begin() as db:
        row = ProviderAccount(
            name=name,
            provider="claude",
            state="ready",
            credential_generation=1,
            max_concurrent=1,
            **more,
        )
        db.add(row)
        db.flush()
        return row.id


def ticket(
    sessions: Any,
    account_id: UUID | None,
    state: str,
    *,
    joined: timedelta,
    sent: timedelta | None = None,
    took: timedelta | None = None,
    about: str = "",
    run: UUID | None = None,
    step: UUID | None = None,
) -> None:
    """A call that joined that long ago, was sent that long ago, and took that long."""
    with sessions.begin() as db:
        sent_at = NOW - sent if sent is not None else None
        db.add(
            ModelCall(
                door="step",
                provider="claude",
                model="sonnet",
                account_id=account_id,
                state=state,
                klass="run",
                workflow="fix-bug",
                run_id=run,
                step_id=step,
                about=about,
                joined_at=NOW - joined,
                sent_at=sent_at,
                ended_at=sent_at + took if sent_at is not None and took is not None else None,
            )
        )


def kinds(sessions: Any) -> list[tuple[str, str]]:
    with sessions() as db:
        return [(entry["name"], entry["kind"]) for entry in calls.still(db, NOW)]


def test_a_lane_that_works_as_usual_is_not_said(world: Any) -> None:  # noqa: F811
    one = account(world.sessions)
    for ago in (300, 200, 100):
        ticket(
            world.sessions,
            one,
            "done",
            joined=timedelta(minutes=ago),
            sent=timedelta(minutes=ago),
            took=timedelta(minutes=10),
        )
    # Out for a quarter of an hour where calls take ten minutes, and one waits behind it.
    ticket(world.sessions, one, "out", joined=timedelta(minutes=16), sent=timedelta(minutes=15))
    ticket(world.sessions, one, "waiting", joined=timedelta(minutes=12))
    assert kinds(world.sessions) == []
    with world.sessions() as db:
        assert calls.still(db, NOW) == []


def test_a_call_that_is_out_far_longer_than_calls_there_take_is_said(
    world: Any,  # noqa: F811
) -> None:
    one = account(world.sessions)
    for ago in (300, 200, 100):
        ticket(
            world.sessions,
            one,
            "done",
            joined=timedelta(minutes=ago),
            sent=timedelta(minutes=ago),
            took=timedelta(minutes=10),
        )
    run = uuid4()
    ticket(
        world.sessions,
        one,
        "out",
        joined=timedelta(minutes=50),
        sent=timedelta(minutes=45),
        about="the fix of #12",
        run=run,
    )
    with world.sessions() as db:
        (said,) = calls.still(db, NOW)
    assert (said["lane"], said["kind"], said["run_id"], said["calls"]) == (
        str(one),
        "out_long",
        str(run),
        1,
    )
    assert said["text"] == (
        "A call to claude one has been out for 45 minutes; calls there take about "
        "10 minutes. It is for: the fix of #12."
    )
    # Where nobody knows how long a call takes, two hours are given.
    other = account(world.sessions, "claude two")
    ticket(world.sessions, other, "out", joined=timedelta(minutes=90), sent=timedelta(minutes=90))
    assert kinds(world.sessions) == [("claude one", "out_long")]
    ticket(world.sessions, other, "out", joined=timedelta(hours=3), sent=timedelta(hours=3))
    assert ("claude two", "out_long") in kinds(world.sessions)
    with world.sessions() as db:
        late = next(e for e in calls.still(db, NOW) if e["name"] == "claude two")
    assert "nobody knows yet how long a call takes there" in late["text"]
    assert late["text"].startswith("A call to claude two has been out for 3 hours")


def step(sessions: Any, name: str) -> UUID:
    with sessions.begin() as db:
        run = SandboxRun(kind="test", state="running", title="t", cancel_requested=False, data={})
        db.add(run)
        db.flush()
        row = SandboxStep(run_id=run.id, position=1, name=name, state="running", attempt=0)
        db.add(row)
        db.flush()
        return row.id


def test_a_step_is_measured_by_steps_of_its_name_and_not_by_the_lanes_questions(
    world: Any,  # noqa: F811
) -> None:
    # One account answers questions in a minute and writes fixes in forty. A fix that is
    # half an hour out was said to stand still at every fix: "calls there take about
    # 1 minutes".
    one = account(world.sessions, "codex one")
    for ago in range(100, 400, 20):
        ticket(
            world.sessions,
            one,
            "done",
            joined=timedelta(minutes=ago),
            sent=timedelta(minutes=ago),
            took=timedelta(minutes=1),
            step=step(world.sessions, "staging"),
        )
    for days in (1, 2, 3):
        ticket(
            world.sessions,
            one,
            "done",
            joined=timedelta(days=days),
            sent=timedelta(days=days),
            took=timedelta(minutes=40),
            step=step(world.sessions, "fix"),
        )
    fixing = step(world.sessions, "fix")
    ticket(
        world.sessions,
        one,
        "out",
        joined=timedelta(minutes=33),
        sent=timedelta(minutes=32),
        about="#2094: fix",
        step=fixing,
    )
    assert kinds(world.sessions) == []
    # Far longer than a fix takes is said, and measured by the fixes.
    with world.sessions.begin() as db:
        late = db.query(ModelCall).filter(ModelCall.step_id == fixing).one()
        late.sent_at = NOW - timedelta(hours=3)
    with world.sessions() as db:
        (said,) = calls.still(db, NOW)
    assert said["text"] == (
        "A call to codex one has been out for 3 hours; the step “fix” takes about "
        "40 minutes. It is for: #2094: fix."
    )
    # A step of a name nobody has run before is measured by its lane, as before.
    ticket(
        world.sessions,
        one,
        "out",
        joined=timedelta(minutes=30),
        sent=timedelta(minutes=30),
        step=step(world.sessions, "new"),
    )
    with world.sessions() as db:
        texts = [entry["text"] for entry in calls.still(db, NOW)]
    assert len(texts) == 1 and "the step “fix” takes about 40 minutes" in texts[0]


def test_calls_that_wait_while_none_is_sent_are_said(world: Any) -> None:  # noqa: F811
    one = account(world.sessions, paused=True)
    ticket(world.sessions, one, "waiting", joined=timedelta(minutes=40))
    ticket(world.sessions, one, "waiting", joined=timedelta(minutes=25))
    with world.sessions() as db:
        (said,) = calls.still(db, NOW)
    assert (said["kind"], said["waiting"]) == ("grows", 2)
    assert said["text"] == (
        "2 calls wait for claude one and none was sent for 40 minutes. It is paused."
    )
    # One was sent five minutes ago: the lane moves.
    ticket(
        world.sessions,
        one,
        "done",
        joined=timedelta(minutes=30),
        sent=timedelta(minutes=5),
        took=timedelta(minutes=1),
    )
    assert kinds(world.sessions) == []
    # A call that waits for an account of its provider, with none to take it.
    ticket(world.sessions, None, "waiting", joined=timedelta(minutes=30))
    with world.sessions() as db:
        (said,) = calls.still(db, NOW)
    assert (said["lane"], said["kind"]) == ("provider:claude", "grows")
    assert said["text"].startswith("1 call has waited for an account of claude for 30 minutes")


def test_a_lane_that_is_closed_for_long_and_a_line_left_emptied_are_said(
    world: Any,  # noqa: F811
) -> None:
    one = account(world.sessions)
    with world.sessions.begin() as db:
        row = db.get(ProviderAccount, one)
        row.state = "limited"
        row.limited_until = datetime.now(UTC) + timedelta(hours=5)
        row.state_reason = "The subscription's limit is reached."
    ticket(world.sessions, one, "waiting", joined=timedelta(minutes=50))
    with world.sessions() as db:
        said = calls.still(db)
    # What waits for a closed lane waits for that: it is said once, as closed.
    assert [(entry["kind"], entry["waiting"]) for entry in said] == [("closed", 1)]
    assert said[0]["text"].startswith("claude one takes no call for another ")
    assert said[0]["text"].endswith(": The subscription's limit is reached.")
    assert said[0]["until"] is not None
    with world.sessions.begin() as db:
        db.get(ProviderAccount, one).limited_until = datetime.now(UTC) + timedelta(minutes=20)
    with world.sessions() as db:
        assert calls.still(db) == []

    # The line emptied and not let go again.
    calls.drain(world.sessions, True)
    with world.sessions() as db:
        assert calls.still(db) == []
        late = calls.still(db, datetime.now(UTC) + timedelta(hours=3))
    # While the line is emptied, what waits waits for that.
    assert [(entry["lane"], entry["kind"]) for entry in late] == [("line", "emptied")]
    assert late[0]["text"].startswith("The line of calls has been emptied for 3 hours")
    calls.drain(world.sessions, False)
    with world.sessions() as db:
        later = calls.still(db, datetime.now(UTC) + timedelta(hours=3))
    # Let go again, the calls that waited are what stands: the lane is open by then.
    assert [(entry["name"], entry["kind"]) for entry in later] == [("claude one", "grows")]


def test_what_stands_still_waits_for_the_administrator_and_is_on_the_page(
    world: Any,  # noqa: F811
) -> None:
    one = account(world.sessions, paused=True)
    run = uuid4()
    with world.sessions.begin() as db:
        db.add(
            ModelCall(
                door="question",
                provider="claude",
                model="sonnet",
                account_id=one,
                state="waiting",
                klass="work",
                workflow="fix-bug",
                run_id=run,
                joined_at=datetime.now(UTC) - timedelta(minutes=45),
                # Whoever asked is still there.
                seen_at=datetime.now(UTC),
            )
        )
    (entry,) = calls.still_inbox(world.sessions)
    assert (entry["kind"], entry["lane"], entry["still"], entry["count"]) == (
        "lane_still",
        "claude one",
        "grows",
        1,
    )
    assert entry["detail"].startswith("1 call waits for claude one and none was sent for 45 min")
    # The same standing still has the same name, so it is told once.
    assert calls.still_inbox(world.sessions)[0]["ref"] == entry["ref"]
    assert entry["ref"].startswith(f"{one}:grows:")

    page = calls.listing(world.sessions)
    assert [said["kind"] for said in page["still"]] == ["grows"]
    lane = next(lane for lane in page["lanes"] if lane["id"] == str(one))
    assert [said["kind"] for said in lane["still"]] == ["grows"]
    assert lane["in_line"] == [
        {"run_id": str(run), "workflow": "fix-bug", "klass": "work", "out": 0, "waiting": 1}
    ]
