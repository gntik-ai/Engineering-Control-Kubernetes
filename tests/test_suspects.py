"""Where a bug most likely is: the files of the code ranked for the agent that fixes it,
from the map of the code, how close the report lies to each file, and a second reader.
No model is asked."""

from __future__ import annotations

import copy
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import httpx
import numpy
import pytest

from engineering_control.db.models import (
    BacklogItem,
    BugFix,
    RecordVector,
    SuspectMeasurement,
)
from engineering_control.engine import suspects
from engineering_control.engine.builtin import BUILTIN
from engineering_control.engine.catalogue import TASKS
from engineering_control.engine.document import parse
from engineering_control.engine.records import FlowRecords
from engineering_control.engine.validate import errors
from engineering_control.sandbox.launcher import Launcher
from tests.test_sandbox_delivery import _prepared, world  # noqa: F401 - a fixture
from tests.test_sandbox_runs import SANDBOXES
from tests.test_workbench import Door, _running, _steps, _tool_log, repo, tools  # noqa: F401


def test_the_map_hands_back_what_each_file_defines_and_answers_many_questions(
    tools: Any,  # noqa: F811
) -> None:
    one = tools.find({"text": "Charging an invoice rounds the cents wrong", "names": True})
    first = one["files"][0]
    assert first["path"] == "packages/billing/src/invoice.ts" and first["names"]
    # Without the asking, nothing more is handed back than before.
    assert "names" not in tools.find({"text": "Charging an invoice"})["files"][0]

    many = tools.suspects(
        {
            "questions": [
                {"key": "a", "text": "Charging an invoice rounds the cents wrong"},
                {"key": "b", "text": "zzzz nothing of the code says this"},
            ],
            "limit": 6,
        }
    )
    # For each question the files in the map's order, each with its score and a reason;
    # the files told once, with what they define; and every path that is code.
    assert [path for path, _score, _why in many["found"]["a"]][0] == first["path"]
    assert many["found"]["b"] == []
    assert many["files"][first["path"]]["names"] == first["names"]
    assert first["path"] in many["code"] and all(isinstance(p, str) for p in many["code"])
    assert many["found"]["a"][0][2], "why the first was found"
    assert many["indexed"]["code"] >= 1


class Reads:
    """Stands where the ranking service is. A text lies where its words put it: one
    direction for each of a few words."""

    WORDS = ("cookie", "session", "invoice", "retry", "render")

    def __init__(self) -> None:
        self.embedded: list[str] = []
        self.pairs: list[tuple[str, list[str]]] = []
        self.fails = False

    def _vector(self, text: str) -> bytes:
        vector = numpy.array(
            [1.0 + text.lower().count(word) for word in self.WORDS], dtype=numpy.float32
        )
        return vector.tobytes()

    async def embed(self, texts: list[str]) -> tuple[str, list[bytes]]:
        if self.fails:
            raise RuntimeError("The ranking service did not answer.")
        self.embedded += texts
        return "test-embedding", [self._vector(text) for text in texts]

    async def rerank(self, query: str, documents: list[str]) -> tuple[str, list[float]]:
        self.pairs.append((query, documents))
        # The second reader likes what speaks of the session best, then of the cookie.
        return "test-reranker", [
            2.0 * text.lower().count("session") + text.lower().count("cookie") for text in documents
        ]


def found(*entries: tuple[str, list[str], bool]) -> list[dict[str, Any]]:
    return [
        {"path": path, "names": names, "test": test, "why": [f"why {path}"], "lines": 10}
        for path, names, test in entries
    ]


@pytest.mark.asyncio
async def test_three_readings_are_put_together_by_rank_and_the_same_gives_the_same() -> None:
    files = found(
        ("src/render.ts", ["render"], False),
        ("src/auth/cookie.ts", ["readCookie", "expireCookie"], False),
        ("src/auth/session.ts", ["Session", "sessionFromCookie"], False),
        ("src/auth/session.test.ts", ["it"], True),
        ("src/billing/invoice.ts", ["Invoice"], False),
    )
    text = "Signing in fails with an expired cookie: the session is kept"
    # The map alone: its own order, the tests after the code they test.
    alone = await suspects.ranked(None, text, files)
    assert list(alone) == [suspects.WORDS]
    assert alone[suspects.WORDS] == [
        "src/render.ts",
        "src/auth/cookie.ts",
        "src/auth/session.ts",
        "src/billing/invoice.ts",
        "src/auth/session.test.ts",
    ]
    reader = Reads()
    orders = await suspects.ranked(reader, text, files, summaries={"src/render.ts": "Draws."})
    assert list(orders) == [suspects.WORDS, suspects.MEANING, suspects.PAIRS]
    # Meaning moves what speaks of the report's words up from where the map put it, and
    # the second reader moves the session to the top.
    assert orders[suspects.MEANING].index("src/auth/session.ts") < orders[suspects.WORDS].index(
        "src/auth/session.ts"
    )
    assert orders[suspects.PAIRS][0] == "src/auth/session.ts"
    assert all(order[-1] == "src/auth/session.test.ts" for order in orders.values())
    # A file is given to the service as where it is, what it defines and its summary.
    assert "src / render.ts\nDefines: render\nDraws." in reader.embedded
    assert reader.pairs[0][0] == text and len(reader.pairs[0][1]) == 4, "the code, not the test"
    # The same report and the same files give the same order.
    again = await suspects.ranked(Reads(), text, files, summaries={"src/render.ts": "Draws."})
    assert again == orders
    method, order = suspects.best(orders)
    assert method == suspects.PAIRS
    # What a run gives is the order the project's measurement found best, and the
    # map's own where nothing was measured or the measured way cannot be made now.
    assert suspects.in_force(orders, suspects.PAIRS) == (suspects.PAIRS, order)
    assert suspects.in_force(orders, "") == (suspects.WORDS, orders[suspects.WORDS])
    alone = {suspects.WORDS: orders[suspects.WORDS]}
    assert suspects.in_force(alone, suspects.PAIRS) == (suspects.WORDS, alone[suspects.WORDS])
    # Best is where the fix's first file stood highest on average; of equals, the way
    # that asks least.
    measured = {
        suspects.WORDS: {"mrr": 0.2343},
        suspects.MEANING: {"mrr": 0.2},
        suspects.PAIRS: {"mrr": 0.1741},
    }
    assert suspects.measured_best(measured) == suspects.WORDS
    assert suspects.measured_best({**measured, suspects.PAIRS: {"mrr": 0.3}}) == suspects.PAIRS
    even = {suspects.MEANING: {"mrr": 0.5}, suspects.PAIRS: {"mrr": 0.5}}
    assert suspects.measured_best(even) == suspects.MEANING
    assert suspects.measured_best({}) == ""
    said = suspects.said(order, files, method, limit=2)
    assert [(entry["place"], entry["path"]) for entry in said] == [
        (1, "src/auth/session.ts"),
        (2, "src/auth/cookie.ts"),
    ]
    assert said[0]["why"] == ["why src/auth/session.ts"]
    told = suspects.note(
        said,
        [
            {
                "number": 7,
                "title": "A cookie outlives its session",
                "pull": 90,
                "files": ["src/auth/cookie.ts"],
                "more_files": 2,
            }
        ],
        method,
    )
    assert "1. src/auth/session.ts (why src/auth/session.ts)" in told
    assert "not a finding" in told
    assert "- #7 A cookie outlives its session (fixed by pull request #90): " in told
    assert "src/auth/cookie.ts and 2 more" in told
    # Orders put together by rank: what stands high in several stands high.
    assert suspects.fused([["a", "b", "c"], ["c", "a", "b"], ["c", "b", "a"]])[0] == "c"
    assert suspects.fused([["a", "b"], ["b", "a"]]) == ["a", "b"], "a tie keeps the first order"


def _ranking(first: str = "tests") -> dict[str, Any]:
    """Deliver issue that ranks where the bug most likely is before the agent implements."""
    raw = copy.deepcopy(BUILTIN["deliver-issue"].as_dict())
    tasks = {task["id"]: task for task in raw["tasks"]}
    tasks[first]["next"] = {"passed": "suspects", "failed": "suspects"}
    raw["tasks"].append(
        {
            "id": "suspects",
            "task": "code.suspects",
            "next": {"found": "implement", "none": "implement"},
        }
    )
    return raw


def _map(*entries: tuple[str, list[str], bool]) -> str:
    files = [
        {"path": path, "names": names, "test": test, "why": ["it defines cookie"], "lines": 40}
        for path, names, test in entries
    ]
    indexed = {"files": 9, "code": 6, "tests": 2, "imports": 4, "reused": 0, "seconds": 0.1}
    return _tool_log("find", {"files": files, "terms": [], "indexed": indexed, "history": 0})


@pytest.mark.asyncio
async def test_the_task_leaves_the_ten_most_likely_files_and_like_fixes_as_a_note(
    world: Any,  # noqa: F811
) -> None:
    assert TASKS["code.suspects"].where == "bench" and not TASKS["code.suspects"].account
    assert errors(parse(_ranking())) == []
    door, reader = Door(), Reads()
    world.launcher = Launcher(
        world.runs,
        world.launcher.cluster,
        SANDBOXES,
        world.github,
        bench_transport=httpx.MockTransport(door),
        grant_key=b"k" * 48,
        ranker=reader,
    )
    world.account("ChatGPT one", "chatgpt")
    world.account("Claude one", "claude")
    # A closed bug like the run's item, whose fix is known.
    with world.sessions.begin() as db:
        item = db.get_one(BacklogItem, world.item_id)
        item.title = "bug: " + item.title
        other = BacklogItem(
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
        )
        db.add(other)
        db.flush()
        for key, vector in ((item.id, [1.0, 0.0]), (other.id, [0.9, 0.436])):
            db.add(
                RecordVector(
                    project_id=item.project_id,
                    kind="bug",
                    record_id=key,
                    model="test-embedding",
                    digest="d",
                    vector=numpy.array(vector, dtype=numpy.float32).tobytes(),
                )
            )
        db.add(
            BugFix(
                item_id=other.id,
                project_id=item.project_id,
                state="found",
                source="pull",
                pull=90,
                title="Expire the cookie with its session",
                files=[{"path": "src/auth/cookie.ts", "status": "modified"}],
                read_at=item.created_at,
            )
        )
        # The project measured its past fixes, and the second reader stood best there:
        # that is the order its runs give. (One that measured nothing is given the
        # map's own order.)
        db.add(
            SuspectMeasurement(
                project_id=item.project_id,
                run_id=uuid4(),
                state="done",
                summary={"best": suspects.PAIRS},
                measured_at=datetime.now(UTC),
            )
        )
    flows = FlowRecords(world.sessions)
    flows.save_draft("deliver-issue", _ranking())
    flows.publish("deliver-issue")
    run = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.step("prepare", _prepared())
    await world.launcher.tick()
    pod = world.fake.pods[next(iter(world.fake.pods))]
    _running(pod)
    door.answers = [
        _map(
            ("src/render.ts", ["render"], False),
            ("src/auth/cookie.ts", ["expireCookie"], False),
            ("src/auth/session.ts", ["sessionFromCookie"], False),
            ("src/auth/session.test.ts", ["it"], True),
        )
    ]
    await world.launcher.tick()
    step = _steps(world, run["id"])["suspects"]
    assert (step["state"], step["outcome"]) == ("succeeded", "found"), step
    # The map was asked for forty files with what each defines.
    question = json.loads(door.handed[0][1]["files"][1]["content"])
    assert (question["limit"], question["names"]) == (suspects.CANDIDATES, True)
    assert question["text"].startswith("Signing in fails with an expired cookie")
    # The report speaks of the cookie: the file that is about it goes first, above the
    # one the map happened to put first.
    assert "the most likely first: src/auth/cookie.ts" in step["detail"]
    assert "1 bug like it was fixed before" in step["detail"]
    data = world.run(run["id"])["data"]
    kept = data["suspects"]
    assert kept["method"] == suspects.PAIRS
    assert [entry["path"] for entry in kept["files"]] == [
        "src/auth/cookie.ts",
        "src/auth/session.ts",
        "src/render.ts",
        "src/auth/session.test.ts",
    ]
    assert [(bug["number"], bug["pull"], bug["files"]) for bug in kept["alike"]] == [
        (7, 90, ["src/auth/cookie.ts"])
    ]
    # The agents after it are told as a note of the run: where to start, not a finding.
    (note,) = data["notes"]
    assert note["task"] == "suspects" and "1. src/auth/cookie.ts" in note["text"]
    assert "#7 bug: a cookie outlives its session (fixed by pull request #90)" in note["text"]
    assert _steps(world, run["id"])["implement"]["state"] == "running"
    world.runs.request_cancel(UUID(run["id"]))
    await world.launcher.tick()

    # Without the ranking service the map's own order stands, and the step says so.
    reader.fails = True
    again = world.runs.start_delivery(world.item_id, toolchain=world.toolchain)
    await world.step("prepare", _prepared())
    await world.launcher.tick()
    _running(world.fake.pods[next(iter(world.fake.pods))])
    door.answers = [_map(("src/render.ts", ["render"], False), ("src/auth/cookie.ts", [], False))]
    await world.launcher.tick()
    step = _steps(world, again["id"])["suspects"]
    assert step["outcome"] == "found" and "could not be asked" in step["detail"]
    assert world.run(again["id"])["data"]["suspects"]["method"] == suspects.WORDS
    world.runs.request_cancel(UUID(again["id"]))
    await world.launcher.tick()
    await world.github.aclose()


# --- measured on bugs whose fix is known -------------------------------------------------


def test_places_are_counted_as_how_often_a_fixs_file_is_among_the_ten() -> None:
    from engineering_control.dashboard import suspect_measures

    assert suspect_measures.place_of(["a", "b", "c"], ["c", "z"]) == 3
    assert suspect_measures.place_of(["a", "b"], ["z"]) is None
    counted = suspect_measures.counted([1, 4, 11, None])
    assert counted == {
        "bugs": 4,
        "in_ten": 2,
        "in_five": 2,
        "first": 1,
        "mrr": round((1 + 1 / 4 + 1 / 11) / 4, 4),
        "not_found": 1,
    }
    assert suspect_measures.counted([])["mrr"] == 0.0


def _gathered(cases: list[dict[str, Any]], files: dict[str, dict[str, Any]]) -> str:
    code = sorted(files)
    found = {case["key"]: case["found"] for case in cases}
    answer = {
        "files": files,
        "found": found,
        "code": code,
        "tests": [path for path in code if files[path]["test"]],
        "indexed": {"code": len(code)},
    }
    return _tool_log("suspects", answer)


@pytest.mark.asyncio
async def test_a_run_gathers_what_the_map_says_of_past_bugs_and_the_console_counts(
    world: Any,  # noqa: F811
) -> None:
    from engineering_control.dashboard.suspect_measures import SuspectMeasures

    door = Door()
    world.launcher = Launcher(
        world.runs,
        world.launcher.cluster,
        SANDBOXES,
        world.github,
        bench_transport=httpx.MockTransport(door),
        grant_key=b"k" * 48,
    )
    measures = SuspectMeasures(world.sessions)
    with world.sessions() as db:
        item = db.get_one(BacklogItem, world.item_id)
        project, repository, section = item.project_id, item.repository, item.section_id
    assert measures.shown("falcone-workflow")["fixes"]["closed"] == 0

    # Six closed bugs whose fix is known: one whose file the map puts first, one whose
    # file meaning has to lift, one whose file is no longer in the code, one whose fix
    # changed a test and nothing else, one whose code was moved since so that only its
    # test is left, and one whose fix changed no code at all.
    bugs: dict[int, str] = {}
    with world.sessions.begin() as db:
        for number, title, fixed in (
            (21, "bug: the session survives sign-out", ["src/auth/session.ts"]),
            (22, "bug: an expired cookie is accepted", ["src/auth/cookie.ts", "docs/auth.md"]),
            (23, "bug: the old exporter crashes", ["src/legacy/export.ts"]),
            (24, "bug: the renderer is not tested", ["tests/render.test.ts"]),
            (25, "bug: the old renderer", ["src/old/render.ts", "tests/render.test.ts"]),
            (26, "bug: the limit is set too low", ["deploy/values.yaml", "docs/limits.md"]),
        ):
            bug = BacklogItem(
                project_id=project,
                section_id=section,
                title=title,
                source="github",
                state="done",
                routed_by="label",
                repository=repository,
                issue_number=number,
                issue_url=f"https://github.com/{repository}/issues/{number}",
                issue_state="closed",
                issue_labels=["bug"],
            )
            db.add(bug)
            db.flush()
            bugs[number] = str(bug.id)
            db.add(
                BugFix(
                    item_id=bug.id,
                    project_id=project,
                    state="found",
                    source="pull",
                    pull=number + 100,
                    files=[{"path": path, "status": "modified"} for path in fixed],
                    read_at=bug.created_at,
                )
            )
    run = world.runs.start_suspects_measure("falcone-workflow", toolchain=world.toolchain)
    # A second one is refused while the first is under way.
    with pytest.raises(Exception, match="being measured already"):
        world.runs.start_suspects_measure("falcone-workflow", toolchain=world.toolchain)
    await world.step("prepare", _prepared())
    await world.launcher.tick()
    _running(world.fake.pods[next(iter(world.fake.pods))])
    files = {
        "src/render.ts": {"names": ["render"], "test": False, "lines": 9},
        "src/auth/session.ts": {"names": ["sessionFromCookie"], "test": False, "lines": 9},
        "src/auth/cookie.ts": {"names": ["expireCookie"], "test": False, "lines": 9},
        "tests/render.test.ts": {"names": [], "test": True, "lines": 9},
    }
    in_order = [[path, 5.0, "it mentions it"] for path in files]
    door.answers = [
        _gathered(
            [
                {"key": bugs[21], "found": [in_order[1], in_order[0], in_order[2]]},
                {"key": bugs[22], "found": in_order},
                {"key": bugs[23], "found": in_order},
                {"key": bugs[24], "found": in_order},
                {"key": bugs[25], "found": in_order},
                {"key": bugs[26], "found": in_order},
            ],
            files,
        )
    ]
    await world.launcher.tick()
    await world.launcher.tick()
    step = _steps(world, run["id"])["gather"]
    assert (step["state"], step["outcome"]) == ("succeeded", "gathered"), step
    # Every past bug was put to the map in one job, with the words of its report.
    asked = json.loads(door.handed[0][1]["files"][1]["content"])
    assert {q["key"] for q in asked["questions"]} == set(bugs.values())
    assert asked["limit"] == suspects.CANDIDATES
    assert any(q["text"].startswith("bug: an expired cookie") for q in asked["questions"])
    assert "asked about 6 closed bugs" in step["detail"]
    assert world.run(run["id"])["state"] == "succeeded"

    # The console ranks what was gathered and counts, by each way of ranking.
    assert measures.due() == [UUID(run["id"])]
    assert measures.shown("falcone-workflow")["run"]["being_measured"] is True
    assert await measures.measure(UUID(run["id"]), Reads()) is True
    assert measures.due() == []
    shown = measures.shown("falcone-workflow")
    assert shown["fixes"] == {
        "closed": 6,
        "found": 6,
        "none": 0,
        "failed": 0,
        "left": 0,
        "with_commit": 0,
        "not_taken": 0,
    }
    assert shown["run"]["being_measured"] is False
    summary = shown["measurement"]["summary"]
    # A fix whose code was moved since has only its test left in the code: it is counted
    # with the ones whose code is gone, not as a fix that changed tests only.
    assert (summary["bugs"], summary["fix_gone"], summary["given"]) == (2, 2, 10)
    # A bug does not lie in the test its fix added: that one is left out, and counted.
    assert summary["tests_only"] == 1
    # Nor in settings and texts.
    assert summary["no_code"] == 1
    # With meaning and with the second reader stand alike here: of equals, the one
    # that asks least is what the project's runs give from now on.
    assert summary["best"] == suspects.MEANING and summary["code_files"] == 4
    by_map, by_all = summary["methods"][suspects.WORDS], summary["methods"][suspects.PAIRS]
    # The map alone puts the cookie's file third for its bug; with meaning it stands
    # second. Both find both among the ten.
    assert (by_map["bugs"], by_map["in_ten"], by_map["first"]) == (2, 2, 1)
    assert (by_all["in_ten"], by_all["first"]) == (2, 1)
    assert by_all["mrr"] > by_map["mrr"]
    cases = {case["number"]: case for case in shown["measurement"]["cases"]}
    assert cases[22]["places"] == {suspects.WORDS: 3, suspects.MEANING: 2, suspects.PAIRS: 2}
    assert cases[22]["fix"] == ["src/auth/cookie.ts"], "the document is no code"
    assert 23 not in cases, "its fix's file is gone from the code: nothing can find it"
    # The bug whose fix stood worst is listed first: what there is to learn from.
    assert [case["number"] for case in shown["measurement"]["cases"]] == [22, 21]
    await world.github.aclose()
