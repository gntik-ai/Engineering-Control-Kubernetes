"""A fix weighed: a plan before the change, a reader that answers in a fixed shape with
passages that are checked to be in the change, a decision model on what the reader
passed, and a third reading where it stays in doubt."""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select

from engineering_control.dashboard.review_settings import ReviewSettingsService
from engineering_control.db.models import (
    BacklogItem,
    ProjectRecord,
    ProjectSection,
    ProviderAccount,
    ReviewSettings,
)
from engineering_control.engine import validate, weighing
from engineering_control.engine.builtin import BUILTIN, CANDIDATE_OF
from engineering_control.engine.catalogue import REVIEW_TASKS, TASKS
from engineering_control.engine.document import parse
from engineering_control.models import decisions, openrouter
from engineering_control.models.sealing import seal
from engineering_control.sandbox import deliver
from tests.test_fix_bug import FOUND, _bugs_test, _installed, _ran_test, _sandbox
from tests.test_model_edits import _answered, stage  # noqa: F401 - ``stage`` is a fixture
from tests.test_models_api import SEALING, said
from tests.test_sandbox_delivery import (  # noqa: F401 - ``world`` is a fixture
    BUNDLE,
    _implemented,
    _log,
    _prepared,
    _ran,
    _reviewed,
    _verified,
    world,
)
from tests.test_suspects import _map
from tests.test_workbench import _bench_pod, _running, _steps


def _agent_of(job: dict) -> dict:
    """The agent's command of a job: a reader's job notes its checkout first."""
    return next(c for c in job["commands"] if c["name"] == "agent")


DIFF = """diff --git a/src/session.ts b/src/session.ts
index 1111111..2222222 100644
--- a/src/session.ts
+++ b/src/session.ts
@@ -10,7 +10,9 @@ export function sessionFromCookie(cookie: Cookie) {
   const session = read(cookie);
-  if (session) {
-    return session;
+  if (session && session.expiresAt > Date.now()) {
+    return session;
   }
+  // An expired cookie is no session.
   return null;
diff --git a/src/session.bug.test.ts b/src/session.bug.test.ts
new file mode 100644
--- /dev/null
+++ b/src/session.bug.test.ts
@@ -0,0 +1,4 @@
+test('an expired cookie is refused', () => {
+  expect(signIn(expiredCookie()).status).toBe(401);
+});
"""


def _answers(**changed: Any) -> dict[str, Any]:
    answer: dict[str, Any] = {
        "decision": "PASS",
        "summary": "The expiry is checked where the session is read.",
        "cause": {
            "answer": "removes_the_cause",
            "file": "src/session.ts",
            "passage": "if (session && session.expiresAt > Date.now()) {",
            "why": "The session was returned without looking at when it ends.",
        },
        "test": {
            "answer": "is_the_bugs",
            "file": "src/session.bug.test.ts",
            "passage": "expect(signIn(expiredCookie()).status).toBe(401);",
            "why": "It asserts what the report expected.",
        },
        "scope": {"answer": "what_the_fix_needs", "file": "", "passage": "", "why": "One line."},
        "breaks": {"answer": "nothing_seen", "file": "", "passage": "", "why": "Callers agree."},
        "findings": [],
    }
    for name, value in changed.items():
        answer[name] = {**answer[name], **value} if isinstance(value, dict) else value
    return answer


def test_a_passage_is_looked_for_in_the_words_of_the_change() -> None:
    texts = weighing.change_texts(DIFF)
    assert set(texts) == {"src/session.ts", "src/session.bug.test.ts"}
    # The marks of the diff are not part of the words, and the lines that say where are
    # not either.
    assert "if (session) {" in texts["src/session.ts"]
    assert "@@" not in texts["src/session.ts"] and "index 1111111" not in texts["src/session.ts"]
    assert texts["src/session.bug.test.ts"].startswith("test('an expired cookie is refused'")

    read = weighing.read(_answers(), DIFF)
    assert read["unsupported"] == read["against"] == read["beside"] == []
    assert [read["answers"][name]["found"] for name in deliver.FIX_QUESTIONS] == [
        True,
        True,
        None,
        None,
    ]
    # Spacing and case do not matter; words that are not in the change do.
    spaced = _answers(cause={"passage": "IF (session  &&  session.expiresAt > Date.now()) {"})
    assert weighing.read(spaced, DIFF)["unsupported"] == []
    invented = _answers(cause={"passage": "if (session.isExpired()) { return null; }"})
    assert weighing.read(invented, DIFF)["unsupported"] == ["cause"]
    # A line copied as the diff shows it carries the diff's mark, and is the change's
    # all the same; so are several such lines.
    marked = _answers(cause={"passage": "+  if (session && session.expiresAt > Date.now()) {"})
    assert weighing.read(marked, DIFF)["unsupported"] == []
    assert weighing.unmarked("+a = 1\n-b = 2\n c") == "a = 1\nb = 2\n c"
    assert weighing.read(_answers(cause={"passage": "+  if (session.isExpired()) {"}), DIFF)[
        "unsupported"
    ] == ["cause"]
    # A passage too short to mean anything is not one, and neither is none at all.
    assert weighing.read(_answers(cause={"passage": "}"}), DIFF)["unsupported"] == ["cause"]
    assert weighing.read(_answers(cause={"passage": "+}"}), DIFF)["unsupported"] == ["cause"]
    assert weighing.read(_answers(test={"passage": ""}), DIFF)["unsupported"] == ["test"]
    # Where the change was cut when it was collected, what is not found cannot be told.
    cut = weighing.read(invented, DIFF, complete=False)
    assert cut["unsupported"] == [] and cut["answers"]["cause"]["found"] is None


def test_what_the_answers_say_of_a_fix_is_told_apart() -> None:
    hides = weighing.read(_answers(cause={"answer": "hides_the_symptom"}), DIFF)
    assert hides["against"] == ["cause"] and hides["beside"] == []
    more = weighing.read(
        _answers(
            scope={
                "answer": "more_than_the_fix_needs",
                "passage": "// An expired cookie is no session.",
            },
            breaks={"answer": "could_break_something", "passage": "nothing like it"},
        ),
        DIFF,
    )
    assert more["against"] == [] and more["beside"] == ["scope", "breaks"]
    assert more["unsupported"] == ["breaks"]
    assert weighing.flags(more) == [
        "it changes more than the fix needs (scope)",
        "it could break something (breaks)",
        "the passage for “breaks” is not in the change",
    ]
    findings = weighing.as_findings(hides)
    assert (
        findings[0]["file"] == "src/session.ts"
        and "hides the symptom" in (findings[0]["description"])
    )
    assert "its passage is in the change" in weighing.told(hides)


def test_a_decision_models_answers_come_to_one_number_or_to_none() -> None:
    assert weighing.number({"fixes": 0.93, "breaks": 0.04, "verdict": "sound"}) == 0.93
    assert weighing.number({"fixes": 0.97, "breaks": 0.2, "verdict": "sound"}) == 0.8
    assert weighing.number({"fixes": 0.2, "breaks": 0.1, "verdict": "incomplete"}) == 0.2
    # What it chose in words has to say the same as its numbers.
    assert weighing.number({"fixes": 0.93, "breaks": 0.04, "verdict": "incomplete"}) is None
    assert weighing.number({"fixes": 0.3, "breaks": 0.04, "verdict": "sound"}) is None
    assert weighing.number({"fixes": None, "breaks": 0.04, "verdict": "sound"}) is None
    assert weighing.number({"fixes": True, "breaks": 0, "verdict": "sound"}) is None

    # The questions as each kind of provider is asked them, and its answers as read.
    routed = decisions.body(
        "openrouter", "google/gemini-decision-1", "s", "t", False, {}, "bug-fix-v1"
    )
    assert set(routed["questions"]) == {"fixes", "breaks", "verdict"}
    assert routed["questions"]["fixes"]["type"] == "noul"
    direct = decisions.body("openai", openrouter.DIRECT_MODEL, "s", "t", False, {}, "bug-fix-v1")
    assert [q["name"] for q in direct["questions"]] == ["fixes", "breaks", "verdict"]
    assert decisions.fix_judgment(
        "openrouter",
        {
            "fixes": {"type": "noul", "noul": 0.9},
            "breaks": {"type": "noul", "noul": 0.1},
            "verdict": {"type": "choice", "choice": "sound"},
        },
    ) == {"fixes": 0.9, "breaks": 0.1, "verdict": "sound"}
    assert decisions.fix_judgment(
        "openai",
        [
            {"name": "fixes", "type": "predicate", "probability": 0.4},
            {"name": "verdict", "type": "choice", "choice": "nonsense"},
        ],
    ) == {"fixes": 0.4, "breaks": None, "verdict": "unclear"}


def test_the_candidate_flow_holds_together_and_is_safe() -> None:
    document = BUILTIN["fix-bug-weighed"]
    assert validate.errors(document) == []
    assert CANDIDATE_OF == {"fix-bug-weighed": "fix-bug"}
    tasks = {node.id: node for node in document.nodes}
    # Nothing is published but by way of the reader's pass, and what costs nothing runs
    # before the reader does.
    assert TASKS["fix.review"].reviewed == ("pass",) and "fix.review" in REVIEW_TASKS
    assert tasks["bundle"].next == {"ok": "review"}
    assert tasks["review"].next == {"pass": "weigh", "changes": "fix"}
    assert tasks["weigh"].next == {"sound": "approve", "doubt": "third", "unweighed": "approve"}
    assert tasks["third"].next == {"pass": "approve", "changes": "fix", "doubt": "approve"}
    assert tasks["plan_read"].next == {"accepted": "fix", "rejected": "fix_plan", "disputed": "fix"}
    # The plan is the maker's: it works on the subscription that writes.
    assert TASKS["fix.plan"].with_writer and not TASKS["fix.plan"].writes
    # A flow in which the reader's "changes" could reach the pull request is refused.
    raw = document.as_dict()
    for task in raw["tasks"]:
        if task["id"] == "review":
            task["next"] = {"pass": "weigh", "changes": "weigh"}
    assert any(problem["rule"] == "publish_reviewed" for problem in validate.errors(parse(raw)))


def _to_candidate(stage: Any) -> None:  # noqa: F811
    with stage.sessions.begin() as db:
        item = db.get(BacklogItem, stage.item_id)
        assert item is not None
        bugs = db.scalars(
            select(ProjectSection).where(
                ProjectSection.project_id == item.project_id, ProjectSection.key == "bugs"
            )
        ).one()
        bugs.flow_key = "fix-bug"
        item.section_id = bugs.id


DECISION_MODEL = "google/gemini-decision-1"
THIRD_MODEL = "model-a"


def _fix_models(stage: Any, *, decision: bool = True, third: bool = True) -> None:  # noqa: F811
    """An account that offers a decision model, and the project's settings naming it and
    a third model."""
    with stage.sessions.begin() as db:
        project = db.scalars(select(ProjectRecord)).one()
        routed = ProviderAccount(
            provider="openrouter",
            name="OpenRouter one",
            state="ready",
            models=[DECISION_MODEL],
            model_catalog={
                DECISION_MODEL: {
                    "endpoints": [openrouter.DECISIONS],
                    "questions": ["choice", "binary"],
                }
            },
        )
        db.add(routed)
        db.flush()
        routed.sealed_key = seal(SEALING, routed.id, "sk-or-v1-" + "a1" * 32)
        # The third model is asked over an API that the stand-in of these tests speaks.
        # Its maker waits for the administrator's word, which the project has here.
        other = db.scalars(
            select(ProviderAccount).where(ProviderAccount.provider == "deepseek")
        ).one()
        other.models = [THIRD_MODEL]
        other.state = "ready"
        db.add(
            ReviewSettings(
                project_id=project.id, makers=["anthropic", "deepseek", "google", "openai"]
            )
        )
    settings = ReviewSettingsService(stage.sessions)
    offered = settings.fixes(project.name)
    assert {"provider": "openrouter", "model": DECISION_MODEL} in offered["decision_models"]
    assert offered["decision"] is None and offered["sure"] == 80
    saved = settings.save_fixes(
        project.name,
        ("openrouter", DECISION_MODEL) if decision else None,
        ("deepseek", THIRD_MODEL) if third else None,
    )
    assert (saved["decision"] is not None, saved["third"] is not None) == (decision, third)


def _decided(fixes: float, breaks: float, verdict: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "dec-1",
            "model": DECISION_MODEL,
            "usage": {"input_tokens": 900, "output_tokens": 12},
            "answers": {
                "fixes": {"type": "noul", "noul": fixes},
                "breaks": {"type": "noul", "noul": breaks},
                "verdict": {"type": "choice", "choice": verdict},
            },
        },
    )


def _third(answer: dict[str, Any]) -> httpx.Response:
    return said(answer)


PLAN = {
    "decision": "PLAN",
    "cause": "sessionFromCookie in src/session.ts returns the session without looking at "
    "expiresAt, so an expired cookie signs in.",
    "changes": [{"file": "src/session.ts", "change": "Return null when expiresAt has passed."}],
    "test": "src/session.bug.test.ts expects 401 for an expired cookie.",
    "risk": "Callers that relied on stale sessions: none seen.",
    "blocked_reason": "",
}
REJECTED = {
    "decision": "REJECT",
    "summary": "The cause is where it shows, not where it is made.",
    "objections": [{"about": "cause", "description": "The expiry is dropped when it is parsed."}],
}
ACCEPTED = {"decision": "ACCEPT", "summary": "The cause is right.", "objections": []}


async def _as_far_as_the_plan(stage: Any) -> dict[str, Any]:  # noqa: F811
    _to_candidate(stage)
    run = stage.runs.start_item(
        stage.item_id, toolchain=stage.toolchain, candidate="fix-bug-weighed"
    )
    assert run["data"]["flow"]["key"] == "fix-bug-weighed"
    await stage.step("prepare", _prepared())
    await _installed(stage, run["id"])
    # Where the bug most likely is: no agent, and the test is written next either way.
    found = _map(("src/session.ts", ["sessionFromCookie"], False))
    handed = [key for key, _job in stage.door.handed if key not in stage.door.done]
    if handed:
        # The workbench was asked in the pass that read what is installed.
        stage.door.done[handed[-1]] = found
    else:
        stage.door.answers = [found]
    for _ in range(3):
        await stage.launcher.tick()
    suspects = _steps(stage, run["id"])["suspects"]
    assert (suspects["state"], suspects["outcome"]) == ("succeeded", "found")
    await _sandbox(stage, "reproduce", _implemented())
    shown = await _bugs_test(
        stage, run["id"], "shown", {**FOUND, "ran": [_ran_test(1)], "passed": False}
    )
    assert shown["outcome"] == "reproduced"
    return run


async def _to_the_reader(stage: Any, run: dict[str, Any]) -> None:  # noqa: F811
    """From the accepted plan to the change as it is collected for its reader."""
    await _sandbox(stage, "fix", _implemented())
    fixed = await _bugs_test(
        stage, run["id"], "fixed", {**FOUND, "ran": [_ran_test(0)], "passed": True}
    )
    assert fixed["outcome"] == "fixed"
    await _sandbox(stage, "verify", _verified(), _verified())
    bundle = {**BUNDLE, "diff": DIFF}
    await _sandbox(stage, "bundle", _log([_ran("bundle", "2 files")], artifact=bundle))


@pytest.mark.asyncio
async def test_a_plan_goes_back_once_and_a_fix_its_reader_passes_is_weighed(
    stage: Any,  # noqa: F811
) -> None:
    _fix_models(stage)
    run = await _as_far_as_the_plan(stage)

    # The plan is the maker's: it works on the subscription that wrote the test, reads
    # only, and names a cause.
    job = await _sandbox(stage, "fix_plan", _reviewed(PLAN, provider="chatgpt"))
    asked = _agent_of(job)["stdin"]
    assert "Before anything is changed, find the cause" in asked
    assert "Where the bug most likely is" in asked or "src/session.ts" in asked
    plan = _steps(stage, run["id"])["fix_plan"]
    assert (plan["state"], plan["outcome"]) == ("succeeded", "planned")
    assert stage.run(run["id"])["data"]["fix_plan"]["times"] == 1
    assert stage.run(run["id"])["data"]["ran"]["fix_plan"] == "chatgpt"

    # A reader of the other subscription does not accept it: it goes back, once, with
    # the objection, before any code is written.
    job = await _sandbox(stage, "plan_read", _reviewed(REJECTED))
    assert "returns the session without looking at expiresAt" in _agent_of(job)["stdin"]
    assert stage.run(run["id"])["data"]["ran"]["plan_read"] == "claude"
    again = await _sandbox(stage, "fix_plan", _reviewed(PLAN, provider="chatgpt"))
    assert "The expiry is dropped when it is parsed." in _agent_of(again)["stdin"]
    assert stage.run(run["id"])["data"]["fix_plan"]["times"] == 2
    # Not accepted a second time: the fix goes on, with the objection beside the plan.
    await _sandbox(stage, "plan_read", _reviewed(REJECTED))
    read = [step for step in stage.run(run["id"])["steps"] if step["name"] == "plan_read"]
    assert [step["outcome"] for step in read] == ["rejected", "disputed"]
    notes = {note["task"]: note["text"] for note in stage.run(run["id"])["data"]["notes"]}
    assert "Cause: sessionFromCookie" in notes["fix_plan"]
    assert "did not accept the plan" in notes["plan_read"]

    # The maker fixes with the plan and the objection among its notes.
    await stage.launcher.tick()
    fix = json.loads(
        next(
            pod
            for pod in stage.fake.pods.values()
            if pod["metadata"]["labels"].get("engineering-control/step") == "fix"
        )["spec"]["containers"][0]["env"][0]["value"]
    )["commands"][0]["stdin"]
    assert "The plan of the fix is among the notes" in fix
    assert "did not accept the plan" in fix and "Cause: sessionFromCookie" in fix
    (pod,) = [pod for key, pod in stage.fake.pods.items() if key.startswith("run-")]
    pod["status"] = {"phase": "Succeeded"}
    stage.fake.logs[pod["metadata"]["name"]] = _implemented()
    await stage.launcher.tick()
    fixed = await _bugs_test(
        stage, run["id"], "fixed", {**FOUND, "ran": [_ran_test(0)], "passed": True}
    )
    assert fixed["outcome"] == "fixed"
    await _sandbox(stage, "verify", _verified(), _verified())
    await _sandbox(
        stage, "bundle", _log([_ran("bundle", "2 files")], artifact={**BUNDLE, "diff": DIFF})
    )

    # The reader rests on a passage the change does not have: it is asked once more,
    # told which, and then answers with passages that are there.
    invented = _answers(cause={"passage": "if (session.isExpired()) { return null; }"})
    job = await _sandbox(stage, "review", _reviewed(invented))
    assert (
        "passage is a passage of the change, copied exactly from the diff"
        in (_agent_of(job)["stdin"])
    )
    assert "Fixed the cookie check." in _agent_of(job)["stdin"]
    once = [step for step in stage.run(run["id"])["steps"] if step["name"] == "review"]
    assert [(step["state"], step["outcome"]) for step in once][0] == ("succeeded", "unsupported")
    stage.provider.answers = [_decided(0.93, 0.04, "sound")]
    job = await _sandbox(stage, "review", _reviewed(_answers()))
    assert "the passage you gave for cause is not in the change" in _agent_of(job)["stdin"]
    review = [step for step in stage.run(run["id"])["steps"] if step["name"] == "review"][-1]
    assert (review["outcome"], review["output"]["read"]["unsupported"]) == ("passed", [])

    # What it passed is weighed by the decision model the project names: sure enough,
    # and it goes on to the administrator without a third reading.
    for _ in range(4):
        await _answered(stage)
    weigh = _steps(stage, run["id"])["weigh"]
    assert (weigh["state"], weigh["outcome"]) == ("succeeded", "sound"), weigh
    assert weigh["output"]["number"] == 0.93 and weigh["output"]["in_doubt"] is False
    asked = next(body for _m, url, body, _a in stage.provider.asked if "decisions" in url)
    assert set(asked["questions"]) == {"fixes", "breaks", "verdict"}
    assert "expect(signIn(expiredCookie()).status).toBe(401);" in asked["state"]
    assert "The bug's test passes after the fix" in asked["state"]
    waiting = stage.run(run["id"])
    assert (waiting["state"], waiting["outcome"]) == ("waiting", "ready")
    assert waiting["detail"] == (
        "A change is ready. Publish it as a pull request, which the platform merges by "
        "itself once all of GitHub's checks are green, or discard it."
    )
    assert "third" not in _steps(stage, run["id"])
    await stage.http.aclose()
    await stage.github.aclose()


@pytest.mark.asyncio
async def test_a_fix_in_doubt_is_read_a_third_time_and_what_stays_in_doubt_waits(
    stage: Any,  # noqa: F811
) -> None:
    _fix_models(stage)
    run = await _as_far_as_the_plan(stage)
    await _sandbox(stage, "fix_plan", _reviewed(PLAN, provider="chatgpt"))
    await _sandbox(stage, "plan_read", _reviewed(ACCEPTED))
    assert _steps(stage, run["id"])["plan_read"]["outcome"] == "accepted"
    await _to_the_reader(stage, run)

    # The reader passes it; the decision model is less sure than the project asks; the
    # third model says what is to change, and it goes back to the maker with that.
    stage.provider.answers = [
        _decided(0.61, 0.1, "sound"),
        _third(
            {
                **_answers(cause={"answer": "hides_the_symptom"}),
                "decision": "REQUEST_CHANGES",
                "summary": "The expiry is still dropped when the cookie is parsed.",
                "findings": [
                    {
                        "severity": "major",
                        "file": "src/cookie.ts",
                        "description": "Keep expiresAt when the cookie is parsed.",
                    }
                ],
            }
        ),
    ]
    await _sandbox(stage, "review", _reviewed(_answers()))
    for _ in range(6):
        await _answered(stage)
    steps = _steps(stage, run["id"])
    assert (steps["weigh"]["outcome"], steps["weigh"]["output"]["number"]) == ("in_doubt", 0.61)
    assert steps["weigh"]["detail"] == (
        "In doubt: the decision model is 61% sure, and 80% is asked."
    )
    assert steps["third"]["outcome"] == "changes_requested", steps["third"]
    third = next(body for _m, url, body, _a in stage.provider.asked if "chat/completions" in url)
    told = json.dumps(third)
    assert "You are the third reader of a fix" in told
    assert "the decision model is 61% sure" in told and "What the first reader answered" in told
    # The maker is given what the third reader found.
    again = (await _sandbox(stage, "fix", _implemented()))["commands"][0]["stdin"]
    assert "Keep expiresAt when the cookie is parsed." in again

    # The second time the reader passes with a reservation: that is in doubt whatever
    # the number, and a third reader that leaves it so sends it to the administrator
    # with the reasons.
    fixed = await _bugs_test(
        stage, run["id"], "fixed", {**FOUND, "ran": [_ran_test(0)], "passed": True}
    )
    assert fixed["outcome"] == "fixed"
    await _sandbox(stage, "verify", _verified(), _verified())
    await _sandbox(
        stage, "bundle", _log([_ran("bundle", "2 files")], artifact={**BUNDLE, "diff": DIFF})
    )
    reserved = _answers(
        scope={
            "answer": "more_than_the_fix_needs",
            "file": "src/session.ts",
            "passage": "// An expired cookie is no session.",
        }
    )
    stage.provider.answers = [
        _decided(0.95, 0.02, "sound"),
        _third(_answers(cause={"passage": "words the change does not have at all"})),
    ]
    await _sandbox(stage, "review", _reviewed(reserved))
    for _ in range(6):
        await _answered(stage)
    waiting = stage.run(run["id"])
    assert (waiting["state"], waiting["outcome"]) == ("waiting", "ready"), waiting["detail"]
    assert waiting["detail"].startswith("A change is ready, and it is in doubt: ")
    assert "it changes more than the fix needs (scope)" in waiting["detail"]
    weighed = waiting["data"]["fix_weighing"]
    assert weighed["in_doubt"] is True and weighed["number"] == 0.95
    assert "third reader: the passage for “cause” is not in the change" in weighed["why"]
    await stage.http.aclose()
    await stage.github.aclose()


@pytest.mark.asyncio
async def test_without_the_models_a_pass_stands_and_a_reservation_waits(
    stage: Any,  # noqa: F811
) -> None:
    # The project names neither model: nothing is asked.
    run = await _as_far_as_the_plan(stage)
    await _sandbox(stage, "fix_plan", _reviewed(PLAN, provider="chatgpt"))
    await _sandbox(stage, "plan_read", _reviewed(ACCEPTED))
    await _to_the_reader(stage, run)
    before = len(stage.provider.asked)
    await _sandbox(stage, "review", _reviewed(_answers()))
    for _ in range(3):
        await stage.launcher.tick()
    weigh = _steps(stage, run["id"])["weigh"]
    assert (weigh["state"], weigh["outcome"]) == ("succeeded", "unweighed"), weigh
    assert weigh["detail"] == (
        "Not weighed: the project names no decision model for fixes. The reader's pass stands."
    )
    assert len(stage.provider.asked) == before, "no model was asked"
    waiting = stage.run(run["id"])
    assert (waiting["state"], waiting["outcome"]) == ("waiting", "ready")
    assert waiting["detail"] == (
        "A change is ready. Publish it as a pull request, which the platform merges by "
        "itself once all of GitHub's checks are green, or discard it."
    )
    assert "third" not in _steps(stage, run["id"])
    await stage.http.aclose()
    await stage.github.aclose()


@pytest.mark.asyncio
async def test_a_pass_that_says_the_symptom_is_hidden_is_not_a_pass(
    stage: Any,  # noqa: F811
) -> None:
    run = await _as_far_as_the_plan(stage)
    await _sandbox(stage, "fix_plan", _reviewed(PLAN, provider="chatgpt"))
    await _sandbox(stage, "plan_read", _reviewed(ACCEPTED))
    await _to_the_reader(stage, run)
    hides = _answers(cause={"answer": "hides_the_symptom", "why": "Only the test's case."})
    await _sandbox(stage, "review", _reviewed(hides))
    review = _steps(stage, run["id"])["review"]
    assert review["outcome"] == "changes_requested"
    assert "passed the change while saying that it hides the symptom" in review["detail"]
    # It goes back to the maker with what the answer says, though no finding was given.
    again = (await _sandbox(stage, "fix", _implemented()))["commands"][0]["stdin"]
    assert "The reader says it hides the symptom: Only the test's case." in again
    await stage.http.aclose()
    await stage.github.aclose()


def test_the_models_of_a_fix_are_the_projects_and_of_makers_it_allows(
    stage: Any,  # noqa: F811
) -> None:
    _fix_models(stage)
    settings = ReviewSettingsService(stage.sessions)
    with stage.sessions() as db:
        name = db.scalars(select(ProjectRecord.name)).one()
    shown = settings.fixes(name)
    assert shown["decision"] == {"provider": "openrouter", "model": DECISION_MODEL}
    assert shown["third"] == {"provider": "deepseek", "model": THIRD_MODEL}
    with pytest.raises(Exception, match="one an account offers"):
        settings.save_fixes(name, ("openrouter", "nobody/decides"), None)
    with pytest.raises(Exception, match="has to be a model of an account"):
        settings.save_fixes(name, None, ("deepseek", "unknown-model"))
    # A model that is named and can no longer be asked is said so, and not asked.
    with stage.sessions.begin() as db:
        account = db.scalars(
            select(ProviderAccount).where(ProviderAccount.provider == "openrouter")
        ).one()
        account.paused = True
    shown = settings.fixes(name)
    assert "is not offered by an account that can be asked" in shown["why"]["decision"]
    with stage.sessions() as db:
        row = db.scalars(select(ReviewSettings)).one()
        assert (row.fix_provider, row.fix_model) == ("openrouter", DECISION_MODEL)
        assert isinstance(row.project_id, UUID)
    assert _bench_pod and _running  # the helpers the run tests share


# --- the reading tried on fixes of the past -------------------------------------------------

OWN, OTHER = "d" * 40, "e" * 40
PARENT = "f" * 40


def _past_fixes(stage: Any) -> None:  # noqa: F811
    """Two closed bugs whose fix is a commit that is known: the run's own item, closed
    last, and one closed before it."""
    from datetime import UTC, datetime

    from engineering_control.db.models import BugFix

    with stage.sessions.begin() as db:
        item = db.get_one(BacklogItem, stage.item_id)
        item.issue_state, item.state = "closed", "done"
        item.github_closed_at = datetime(2026, 11, 2, tzinfo=UTC)
        earlier = BacklogItem(
            project_id=item.project_id,
            section_id=item.section_id,
            title="bug: a cookie outlives its session",
            source="github",
            state="done",
            routed_by="label",
            repository=item.repository,
            issue_number=7,
            issue_url=f"https://github.com/{item.repository}/issues/7",
            issue_state="closed",
            issue_labels=["bug"],
            github_closed_at=datetime(2026, 11, 1, tzinfo=UTC),
        )
        db.add(earlier)
        db.flush()
        for bug, sha, pull in ((item, OWN, 90), (earlier, OTHER, 80)):
            db.add(
                BugFix(
                    item_id=bug.id,
                    project_id=bug.project_id,
                    state="found",
                    source="pull",
                    pull=pull,
                    sha=sha,
                    files=[{"path": "src/session.ts", "status": "modified"}],
                    more={"others": [], "unmerged": [], "read": 2},
                    read_at=item.created_at,
                )
            )


def _pods_of(stage: Any, step: str) -> dict[str, dict[str, Any]]:  # noqa: F811
    """The sandboxes of a step that are under way, by their run."""
    return {
        pod["metadata"]["labels"]["engineering-control/run"]: pod
        for key, pod in stage.fake.pods.items()
        if key.startswith("run-")
        and pod["metadata"]["labels"].get("engineering-control/step") == step
        and pod["status"]["phase"] != "Succeeded"
    }


async def _end(stage: Any, step: str, logs: dict[str, str] | str) -> dict[str, dict[str, Any]]:  # noqa: F811
    """End every sandbox of that step with its run's log, and let the launcher read."""
    for _ in range(4):
        pods = _pods_of(stage, step)
        if pods:
            break
        await stage.launcher.tick()
    assert pods, (step, list(stage.fake.pods))
    for run, pod in pods.items():
        pod["status"] = {"phase": "Succeeded"}
        stage.fake.logs[pod["metadata"]["name"]] = logs if isinstance(logs, str) else logs[run]
    await stage.launcher.tick()
    return pods


@pytest.mark.asyncio
async def test_the_reading_is_tried_on_fixes_that_were_merged(stage: Any) -> None:  # noqa: F811
    from engineering_control.dashboard.weighing_measures import WeighingMeasures

    _fix_models(stage)
    measures = WeighingMeasures(stage.sessions)
    name = "falcone-workflow"
    before = measures.shown(name)
    assert (before["can_measure"], before["measurement"]) == (False, None)
    with pytest.raises(Exception, match="fewer than two"):
        stage.runs.start_weighing_measure(name, toolchain=stage.toolchain, bugs=1)
    _past_fixes(stage)
    shown = measures.shown(name)
    assert (shown["can_measure"], shown["most"]) == (True, 2)
    assert shown["models"]["decision"] == {"provider": "openrouter", "model": DECISION_MODEL}

    # One bug is two runs: its own fix against its report, and the fix of the bug closed
    # before it against the same report. Each checks the fix out with the commit before.
    runs = stage.runs.start_weighing_measure(name, toolchain=stage.toolchain, bugs=1)
    assert [run["data"]["measure"]["kind"] for run in runs] == ["own", "other"]
    assert [run["data"]["at_commit"] for run in runs] == [OWN, OTHER]
    assert all(run["data"]["issue"]["number"] == 11 for run in runs)
    assert runs[1]["title"].startswith("Reading the fix of #7 against #11 ")
    with pytest.raises(Exception, match="being measured already"):
        stage.runs.start_weighing_measure(name, toolchain=stage.toolchain, bugs=1)
    own, other = (run["id"] for run in runs)

    await stage.launcher.tick()
    job = json.loads(_pods_of(stage, "prepare")[own]["spec"]["containers"][0]["env"][0]["value"])
    checkout = job["commands"][0]
    assert "fetch --quiet --depth 2 origin" in checkout["argv"][-1]
    assert checkout["env"]["COMMIT"] == OWN and job["commands"][1]["name"] == "parent"
    await _end(
        stage,
        "prepare",
        {
            own: _log([_ran("checkout", f"{OWN}\n"), _ran("parent", f"{PARENT}\n")]),
            other: _log([_ran("checkout", f"{OTHER}\n"), _ran("parent", f"{PARENT}\n")]),
        },
    )
    data = stage.run(own)["data"]
    # What lies between the commit before and the fix is the change that is read.
    assert (data["base_sha"], data["head"]) == (PARENT, OWN)
    await _end(stage, "install", _log([_ran("install 1")]))
    bundle = {**BUNDLE, "base": PARENT, "diff": DIFF}
    await _end(
        stage,
        "bundle",
        {
            own: _log([_ran("bundle", "2 files")], artifact={**bundle, "head": OWN}),
            other: _log([_ran("bundle", "2 files")], artifact={**bundle, "head": OTHER}),
        },
    )
    # The reader passes the bug's own fix, and asks for changes on the other bug's.
    declined = {
        **_answers(cause={"answer": "neither", "why": "It is about another cookie."}),
        "decision": "REQUEST_CHANGES",
        "summary": "This change does not touch what the report describes.",
    }
    # The decision model is asked about both: a measurement wants its number for every
    # fix that was read, also one its reader turned down.
    stage.provider.answers = [_decided(0.9, 0.05, "sound"), _decided(0.9, 0.05, "sound")]
    reading = None
    for _ in range(6):
        reading = _pods_of(stage, "review")
        if len(reading) == 2:
            break
        await stage.launcher.tick()
    assert reading is not None and set(reading) == {own, other}
    asked = json.loads(reading[other]["spec"]["containers"][0]["env"][0]["value"])
    assert f"git diff {PARENT}..HEAD" in _agent_of(asked)["stdin"]
    for run, pod in reading.items():
        provider = pod["metadata"]["labels"].get("engineering-control/provider") or (
            stage.run(run)["steps"][-1].get("provider")
        )
        answer = _answers() if run == own else declined
        pod["status"] = {"phase": "Succeeded"}
        stage.fake.logs[pod["metadata"]["name"]] = _reviewed(
            answer, provider="chatgpt" if provider == "chatgpt" else "claude"
        )
    await stage.launcher.tick()
    for _ in range(4):
        await _answered(stage)

    ended = {run: stage.run(run) for run in (own, other)}
    assert (ended[own]["state"], ended[own]["outcome"]) == ("succeeded", "sound"), ended[own]
    assert (ended[other]["state"], ended[other]["outcome"]) == ("succeeded", "sound")
    assert "third" not in _steps(stage, other), "what the reader turned down is not read again"
    assert "pull" not in stage.hub.created, "nothing is published by a measurement"

    measured = measures.shown(name)["measurement"]
    assert measured["under_way"] == 0
    by_kind = {case["kind"]: case for case in measured["cases"]}
    assert (by_kind["own"]["reader"], by_kind["own"]["number"]) == ("pass", 0.9)
    assert by_kind["own"]["weighed"] == "sound" and by_kind["own"]["fix_of"] == 11
    assert (by_kind["other"]["reader"], by_kind["other"]["fix_of"]) == ("changes", 7)
    assert by_kind["other"]["answers"]["cause"] == "neither"
    assert measured["counted"]["own"] == {
        "runs": 1,
        "read": 1,
        "a_fix": 1,
        "passed": 1,
        "weighed": 1,
        "sure": 1,
        "on": 1,
        "third_asked": 0,
        "asked_twice": 0,
        "unsupported": 0,
        "numbers": [0.9],
    }
    # The other bug's fix: weighed beside its reader's word, and gone on nowhere.
    assert (by_kind["other"]["number"], by_kind["other"]["weighed"]) == (0.9, "sound")
    assert measured["counted"]["other"] == {
        "runs": 1,
        "read": 1,
        "a_fix": 0,
        "passed": 0,
        "weighed": 1,
        "sure": 1,
        "on": 0,
        "third_asked": 0,
        "asked_twice": 0,
        "unsupported": 0,
        "numbers": [0.9],
    }
    await stage.http.aclose()
    await stage.github.aclose()


def test_a_past_fix_is_not_blocked_by_the_files_an_agent_may_not_change() -> None:
    from engineering_control.engine.prompts import _PAST_FIX, _REVIEW_BLOCKER, CONTRACTS

    reader = CONTRACTS["fix_reviewer"]
    values = {
        "subject": "issue #11",
        "repository": "o/r",
        "base_sha": "a" * 40,
        "issue": {"title": "Signing in fails", "body": "It does."},
        "summary": "",
        "toolchain": deliver.Toolchain(),
    }
    # A fix of today: a change to .github/ blocks it, as for every change.
    today = reader.render({}, values)
    assert _REVIEW_BLOCKER in today and _PAST_FIX not in today
    # A fix of the past that is only read: those files do not block it.
    past = reader.render({}, {**values, "measured": True})
    assert _PAST_FIX in past and _REVIEW_BLOCKER not in past


@pytest.mark.asyncio
async def test_a_reader_that_stops_a_fix_keeps_its_answers(stage: Any) -> None:  # noqa: F811
    run = await _as_far_as_the_plan(stage)
    await _sandbox(stage, "fix_plan", _reviewed(PLAN, provider="chatgpt"))
    await _sandbox(stage, "plan_read", _reviewed(ACCEPTED))
    await _to_the_reader(stage, run)
    stopped = {**_answers(), "decision": "BLOCKED", "summary": "It should not be made."}
    await _sandbox(stage, "review", _reviewed(stopped))
    review = _steps(stage, run["id"])["review"]
    assert (review["state"], review["outcome"]) == ("failed", "rejected")
    # What it answered to the four questions stays with the step, for a measurement.
    assert review["output"]["read"]["answers"]["cause"]["answer"] == "removes_the_cause"
    await stage.http.aclose()
    await stage.github.aclose()
