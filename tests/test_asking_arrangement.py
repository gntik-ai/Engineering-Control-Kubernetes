"""The arrangement a model that writes code is asked in (C1 of
docs/design/inkling-models.md): an answer without the asked shape is asked for again as
often as the question says, told what was wrong each time; a model that reasons gets
room for its reasoning; the upstreams of a model at OpenRouter are listed with whether
each holds a model to a shape; and a task can have the shape held in a loop."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from engineering_control.engine import asking
from engineering_control.engine.catalogue import ASK_AGAIN, TASKS
from engineering_control.models import openrouter
from engineering_control.models.service import ModelError, Models, limit_of
from tests.test_models_api import GOOD, SEALING, Asked, question, said


@pytest.mark.asyncio
async def test_an_answer_of_another_shape_is_asked_for_as_often_as_the_question_says(
    asked: Asked,
) -> None:
    from dataclasses import replace

    asked.account("Kimi one", "kimi", endpoint="china")
    three = replace(question(("kimi", "model-a")), again=3)
    asked.provider.answers = [
        said("I think it passes."),
        said({"decision": "PASS"}),
        said({"decision": "PASS", "summary": 1}),
        said(GOOD),
    ]
    reply = await asked.models.ask(three)
    assert reply.asked == 4 and reply.data == GOOD
    assert reply.usage["input"] == 4800, "every asking is counted"
    sent = [entry[2]["messages"][1]["content"] for entry in asked.provider.asked[-4:]]
    assert "could not be used" not in sent[0]
    assert "An earlier answer could not be used: it was not a JSON object." in sent[1]
    # From the third asking on, it is told what was wrong with each answer before.
    assert (
        "2 earlier answers could not be used. The last: the answer has no summary. "
        "Before it: it was not a JSON object." in sent[2]
    )
    assert "3 earlier answers could not be used. The last: summary is not of the kind" in sent[3]
    assert "Before it: it was not a JSON object; the answer has no summary." in sent[3]
    assert all(len(entry[2]["messages"]) == 2 for entry in asked.provider.asked[-4:])

    # Four answers without the shape: it says how often it asked, and the last reason.
    asked.provider.answers = [said({"decision": "PASS"})] * 4
    with pytest.raises(ModelError, match="gave no answer of the asked shape 4 times: the answer"):
        await asked.models.ask(three)
    # Never more than three times again, whatever a question says; and not at all.
    asked.provider.answers = [said("no")] * 9
    before = len(asked.provider.asked)
    with pytest.raises(ModelError, match="asked shape 4 times"):
        await asked.models.ask(replace(three, again=40))
    assert len(asked.provider.asked) - before == 4
    asked.provider.answers = [said("no"), said(GOOD)]
    with pytest.raises(ModelError, match="gave no answer of the asked shape: it was not"):
        await asked.models.ask(replace(three, again=0))
    asked.provider.answers = []
    await asked.http.aclose()


def test_a_model_that_reasons_gets_room_for_it() -> None:
    from dataclasses import replace

    reasons = {"parameters": ["structured_outputs", "reasoning"], "max_output": 943_718}
    plain = {"parameters": ["structured_outputs"], "max_output": 943_718}
    small = {"parameters": ["include_reasoning"], "max_output": 20_000}
    asks = replace(question(("openrouter", "maker/model")), max_tokens=8000)
    roomy = replace(asks, room=True)
    # Without the word of the question nothing changes: a review says its own room.
    assert limit_of(asks, reasons) == 8000
    # As much again, and 16,000 at the least; never more than the model can write.
    assert limit_of(roomy, reasons) == 24_000
    assert limit_of(replace(roomy, max_tokens=32_000), reasons) == 64_000
    assert limit_of(roomy, plain) == 8000
    assert limit_of(roomy, small) == 20_000
    assert limit_of(roomy, {}) == 8000


ENDPOINTS = {
    "data": {
        "id": "maker/model",
        "endpoints": [
            {
                "provider_name": "Dear",
                "tag": "dear/fp8",
                "quantization": "fp8",
                "max_completion_tokens": 131072,
                "supported_parameters": ["max_tokens", "reasoning", "structured_outputs"],
                "pricing": {"prompt": "0.0000003", "completion": "0.000001"},
                "uptime_last_30m": 99.96,
            },
            {
                "provider_name": "Cheap",
                "tag": "cheap",
                "max_completion_tokens": 943718,
                "supported_parameters": ["max_tokens", "response_format"],
                "pricing": {"prompt": "0.000000075", "completion": "0.00000025"},
                "uptime_last_30m": None,
            },
            {"provider_name": "No tag"},
        ],
    }
}


@pytest.mark.asyncio
async def test_the_upstreams_of_a_model_are_listed_with_what_each_holds(tmp_path: Path) -> None:
    world = Asked(tmp_path)
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.path == "/api/v1/models/maker/model/endpoints"
        return httpx.Response(200, json=ENDPOINTS)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as http:
        models = Models(world.sessions, SEALING, http=http)
        # Without an account that can be asked there is nothing to list with.
        with pytest.raises(ModelError, match="No OpenRouter account"):
            await models.upstreams("maker/model")
        world.account("Router", "openrouter")
        found = await models.upstreams("maker/model")
        # The cheapest first; each by the name a task asks for it by.
        assert [entry["id"] for entry in found] == ["cheap", "dear/fp8"]
        cheap, dear = found
        assert (cheap["holds_shape"], cheap["reasons"], cheap["output"]) == (False, False, 0.25)
        assert (dear["holds_shape"], dear["reasons"], dear["max_output"]) == (True, True, 131072)
        assert (dear["name"], dear["quantization"], dear["uptime"]) == ("Dear", "fp8", 100.0)
        assert len(seen) == 1 and seen[0].method == "GET"
        # A name that is no model of OpenRouter's is not asked about.
        with pytest.raises(ModelError, match="as OpenRouter writes it"):
            await models.upstreams("../key")
        assert len(seen) == 1
    world.engine.dispose()


def test_what_a_listing_says_of_an_upstream() -> None:
    assert openrouter.upstream({"tag": "not a tag"}) is None
    assert openrouter.reasons({"parameters": ["include_reasoning"]})
    assert not openrouter.reasons({"parameters": "reasoning"})


def test_a_model_task_says_how_often_it_asks_again_and_whether_the_shape_is_held() -> None:
    for name in ("model.choose", "model.edit", "model.judge", "model.report"):
        params = {param.name: param for param in TASKS[name].params}
        assert (params["again"].default, params["again"].low, params["again"].high) == (
            ASK_AGAIN,
            0,
            3,
        )
        assert params["shape"].choices == ("automatic", "held")
        assert "reasons" in params["tokens"].doc
    assert json.dumps(asking.ASK_AGAIN) == "3"


def test_the_quick_check_runs_a_typescript_test_for_nodes_own_runner(
    tmp_path: Path, monkeypatch: Any
) -> None:
    from engineering_control.sandbox.bench import tools

    monkeypatch.setattr(tools, "REPO", str(tmp_path))
    (tmp_path / "package.json").write_text('{"name": "root", "packageManager": "pnpm@10.0.0"}')
    package = tmp_path / "packages" / "fixtures"
    (package / "src").mkdir(parents=True)
    (package / "package.json").write_text(
        json.dumps({"scripts": {"test": "tsc -p tsconfig.json && node --test dist/"}})
    )
    (package / "src" / "loader.test.ts").write_text(
        "import { test } from 'node:test';\ntest('loads', () => {});\n"
    )
    # The package's own test script calls node --test: it is run, by the repository's
    # package manager, in the package. It is given no file: it runs what the package has.
    assert tools.runner_of("packages/fixtures/src/loader.test.ts") == (
        "node --test, by the package's own test script",
        "packages/fixtures",
        ["pnpm", "run", "test"],
        "",
    )
    # Where tsx is installed, the file is run alone through it.
    program = package / "node_modules" / ".bin" / "tsx"
    program.parent.mkdir(parents=True)
    program.write_text("#!/bin/sh\n")
    assert tools.runner_of("packages/fixtures/src/loader.test.ts") == (
        "node --test",
        "packages/fixtures",
        ["node", "--import", "tsx", "--test"],
        "src/loader.test.ts",
    )
    program.unlink()
    # A test written for node --test in a package whose script does not call it.
    other = tmp_path / "packages" / "other"
    (other / "src").mkdir(parents=True)
    (other / "package.json").write_text('{"scripts": {"test": "echo none"}}')
    (other / "src" / "a.test.ts").write_text("import test from 'node:test';\n")
    assert "neither is tsx installed" in str(tools.runner_of("packages/other/src/a.test.ts"))
    # And one nothing says is for node --test is told so, as before.
    (other / "src" / "b.test.ts").write_text("export {};\n")
    assert "nothing says it is for node --test" in str(
        tools.runner_of("packages/other/src/b.test.ts")
    )
    # Run as the quick check runs it: once for the package, whatever tests of it changed.
    (package / "src" / "matrix.test.ts").write_text("import { test } from 'node:test';\n")
    ran: list[tuple[list[str], str]] = []

    def run(argv: list[str], folder: str, seconds: float) -> dict[str, Any]:
        ran.append((argv, folder))
        return {"exit_code": 1, "seconds": 0.1, "timed_out": False, "said": "1 failing"}

    monkeypatch.setattr(tools, "_run", run)
    monkeypatch.setattr(
        tools,
        "index",
        lambda: {
            "files": {
                f"packages/fixtures/src/{name}.test.ts": {
                    "test": True,
                    "lang": "typescript",
                    "imports": [],
                }
                for name in ("loader", "matrix")
            }
        },
    )
    answer = tools.tests(
        {"paths": [f"packages/fixtures/src/{n}.test.ts" for n in ("loader", "matrix")]}
    )
    assert ran == [(["pnpm", "run", "test"], "packages/fixtures")]
    [group] = answer["ran"]
    assert group["line"] == "[packages/fixtures] pnpm run test" and group["files"] == 0
    assert answer["unrunnable"] == [] and answer["passed"] is False
    # npm where nothing names another manager; yarn by its lockfile.
    assert tools._manager("packages/fixtures") == "pnpm"
    (tmp_path / "package.json").write_text('{"name": "root"}')
    assert tools._manager("packages/fixtures") == "npm"
    (tmp_path / "yarn.lock").write_text("")
    assert tools._manager("packages/fixtures") == "yarn"


@pytest.fixture
def asked(tmp_path: Path) -> Any:
    world = Asked(tmp_path)
    yield world
    world.engine.dispose()
